"""Google Gemini via the official `google-genai` SDK (async client: `client.aio`)."""

import math
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from core.llm.base import LLMProvider
from core.llm.errors import ProviderError, ProviderTimeoutError, TransientError, error_from_status
from core.llm.types import ChatMessage, Completion, EmbedTask

# Gemini's documented task types for retrieval.
_EMBED_TASK_TYPES: dict[EmbedTask, str] = {
    "document": "RETRIEVAL_DOCUMENT",
    "query": "RETRIEVAL_QUERY",
}

# google-genai uses httpx2 when installed, otherwise httpx. Network errors from either are transient.
_NETWORK_ERRORS = (httpx.TransportError, httpx2.TransportError)


class GeminiProvider(LLMProvider):
    def __init__(self, api_key: str, *, name: str = "gemini") -> None:
        self.name = name
        # The SDK's own retries are off by default; our gateway does retries.
        self._client = genai.Client(api_key=api_key)

    # --- helpers -------------------------------------------------------------

    @staticmethod
    def _to_contents(messages: Sequence[ChatMessage]) -> tuple[str | None, list[types.Content]]:
        """System messages become `system_instruction`; 'assistant' is called 'model' in Gemini."""
        system = "\n\n".join(m.content for m in messages if m.role == "system") or None
        contents: list[types.Content] = []
        for m in messages:
            if m.role == "system":
                continue
            parts = [types.Part.from_text(text=m.content)]
            parts += [types.Part.from_bytes(data=img.data, mime_type=img.mime_type) for img in m.images]
            contents.append(types.Content(role="user" if m.role == "user" else "model", parts=parts))
        return system, contents

    def _config(
        self,
        messages: Sequence[ChatMessage],
        temperature: float | None,
        max_tokens: int | None,
        **extra: Any,
    ) -> tuple[list[types.Content], types.GenerateContentConfig]:
        system, contents = self._to_contents(messages)
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            max_output_tokens=max_tokens,
            **extra,
        )
        return contents, config

    @staticmethod
    def _usage(response: types.GenerateContentResponse) -> tuple[int, int]:
        usage = response.usage_metadata
        if usage is None:
            return 0, 0
        # "Thinking" tokens are billed as output, so count them too.
        out = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
        return usage.prompt_token_count or 0, out

    def _error(self, exc: Exception, model: str) -> ProviderError:
        if isinstance(exc, genai_errors.APIError):
            return error_from_status(
                exc.code, exc.message or str(exc), provider=self.name, model=model,
                retry_after_s=_retry_after(exc),
            )
        if isinstance(exc, (httpx.TimeoutException, httpx2.TimeoutException)):
            return ProviderTimeoutError("request timed out", provider=self.name, model=model)
        return TransientError(f"network error: {type(exc).__name__}", provider=self.name, model=model)

    # --- LLMProvider ---------------------------------------------------------

    async def generate(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        contents, config = self._config(messages, temperature, max_tokens)
        try:
            response = await self._client.aio.models.generate_content(
                model=model, contents=contents, config=config
            )
        except (genai_errors.APIError, *_NETWORK_ERRORS) as exc:
            raise self._error(exc, model) from exc
        tokens_in, tokens_out = self._usage(response)
        return Completion(text=response.text or "", tokens_in=tokens_in, tokens_out=tokens_out)

    async def stream(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[Completion]:
        contents, config = self._config(messages, temperature, max_tokens)
        tokens_in = tokens_out = 0
        try:
            response_stream = await self._client.aio.models.generate_content_stream(
                model=model, contents=contents, config=config
            )
            async for chunk in response_stream:
                if chunk.usage_metadata is not None:  # cumulative; the last one is the total
                    tokens_in, tokens_out = self._usage(chunk)
                if chunk.text:
                    yield Completion(text=chunk.text)
        except (genai_errors.APIError, *_NETWORK_ERRORS) as exc:
            raise self._error(exc, model) from exc
        yield Completion(tokens_in=tokens_in, tokens_out=tokens_out)

    async def generate_json(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        # Gemini supports structured output natively: the model is constrained to the schema.
        contents, config = self._config(
            messages, temperature, max_tokens,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=model, contents=contents, config=config
            )
        except (genai_errors.APIError, *_NETWORK_ERRORS) as exc:
            raise self._error(exc, model) from exc
        tokens_in, tokens_out = self._usage(response)
        return Completion(text=response.text or "", tokens_in=tokens_in, tokens_out=tokens_out)

    async def embed(
        self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int
    ) -> list[list[float]]:
        config = types.EmbedContentConfig(task_type=_EMBED_TASK_TYPES[task], output_dimensionality=dim)
        try:
            response = await self._client.aio.models.embed_content(
                model=model, contents=list(texts), config=config
            )
        except (genai_errors.APIError, *_NETWORK_ERRORS) as exc:
            raise self._error(exc, model) from exc
        vectors = [list(e.values or []) for e in response.embeddings or []]
        # Docs: gemini-embedding-001 is only pre-normalized at 3072 dims;
        # smaller dims "must be manually normalized". Normalizing again is harmless.
        return [l2_normalize(v) for v in vectors]

    async def aclose(self) -> None:
        await self._client.aio.aclose()


def l2_normalize(vector: list[float]) -> list[float]:
    """Scale a vector to length 1, so cosine similarity = dot product."""
    norm = math.sqrt(sum(x * x for x in vector))
    return vector if norm == 0 else [x / norm for x in vector]


def _retry_after(exc: genai_errors.APIError) -> float | None:
    """Gemini puts the wait time in the error body (RetryInfo.retryDelay, e.g. "33s")
    and sometimes in a Retry-After header."""
    response = getattr(exc, "response", None)
    header = response.headers.get("retry-after") if response is not None and hasattr(response, "headers") else None
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    details = exc.details if isinstance(exc.details, dict) else {}
    for item in details.get("error", {}).get("details", []) or []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            match = re.match(r"^([\d.]+)s$", str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    return None
