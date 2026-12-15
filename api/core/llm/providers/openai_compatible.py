"""ONE provider class for every vendor that speaks the OpenAI Chat Completions API.

Groq and OpenRouter both do, so they are the same class with a different
`base_url` and key. Adding another such vendor later is configuration only.
"""

import base64
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel

from core.llm.base import LLMProvider
from core.llm.errors import ProviderError, ProviderTimeoutError, TransientError, error_from_status
from core.llm.types import (
    AudioInput,
    ChatMessage,
    Completion,
    SttCompletion,
    SttSegment,
    ToolCall,
    ToolCompletion,
    ToolSpec,
)


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, *, name: str, api_key: str, base_url: str, vision_models: frozenset[str] = frozenset()) -> None:
        self.name = name
        self._vision_models = vision_models
        # max_retries=0: the gateway owns retries, so they are not done twice.
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0)

    # --- helpers -------------------------------------------------------------

    def _to_messages(self, model: str, messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "tool":
                result.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
                continue
            if m.tool_calls:
                result.append({
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                        for c in m.tool_calls
                    ],
                })
                continue
            if m.images and model in self._vision_models:
                content: Any = [{"type": "text", "text": m.content}] + [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{base64.b64encode(img.data).decode()}"},
                    }
                    for img in m.images
                ]
            else:
                content = m.content
            result.append({"role": m.role, "content": content})
        return result

    def _error(self, exc: Exception, model: str) -> ProviderError:
        if isinstance(exc, openai.APIStatusError):
            return error_from_status(
                exc.status_code, _short_message(exc), provider=self.name, model=model,
                retry_after_s=_retry_after(exc.response.headers),
            )
        if isinstance(exc, openai.APITimeoutError):
            return ProviderTimeoutError("request timed out", provider=self.name, model=model)
        return TransientError(f"network error: {type(exc).__name__}", provider=self.name, model=model)

    @staticmethod
    def _params(temperature: float | None, max_tokens: int | None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if temperature is not None:
            params["temperature"] = temperature
        if max_tokens is not None:
            params["max_completion_tokens"] = max_tokens
        return params

    # --- LLMProvider ---------------------------------------------------------

    async def generate(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        return await self._complete(model, messages, self._params(temperature, max_tokens))

    async def generate_json(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        # "JSON mode" is the widely supported option across OpenAI-compatible vendors.
        # The schema itself is in the prompt (added by the gateway) and validated afterwards.
        params = self._params(temperature, max_tokens) | {"response_format": {"type": "json_object"}}
        return await self._complete(model, messages, params)

    async def transcribe(
        self, model: str, audio: AudioInput, *, language: str | None = None
    ) -> SttCompletion:
        extension = {"audio/flac": "flac", "audio/wav": "wav", "audio/ogg": "ogg"}.get(audio.mime_type, "flac")
        try:
            result = await self._client.audio.transcriptions.create(
                model=model,
                # A fixed name: the user's file name never leaves our server.
                file=(f"audio.{extension}", audio.data, audio.mime_type),
                response_format="verbose_json",
                timestamp_granularities=["segment"],
                temperature=0,
                **({"language": language} if language else {}),
            )
        except (openai.APIStatusError, openai.APIConnectionError) as exc:
            raise self._error(exc, model) from exc
        segments = [
            SttSegment(start=s.start, end=max(s.start, s.end), text=s.text.strip(),
                       no_speech_prob=s.no_speech_prob or 0.0, avg_logprob=s.avg_logprob or 0.0)
            for s in result.segments or []
        ]
        return SttCompletion(text=result.text, segments=segments, language=result.language)

    async def generate_with_tools(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ToolCompletion:
        params = self._params(temperature, max_tokens) | {
            "tools": [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ],
            "tool_choice": "auto",
        }
        try:
            response = await self._client.chat.completions.create(
                model=model, messages=self._to_messages(model, messages), **params  # type: ignore[call-overload]
            )
        except (openai.APIStatusError, openai.APIConnectionError) as exc:
            raise self._error(exc, model) from exc
        message = response.choices[0].message if response.choices else None
        calls: list[ToolCall] = []
        for call in (message.tool_calls if message else None) or []:
            function = getattr(call, "function", None)
            if function is None:
                continue
            try:
                arguments = json.loads(function.arguments or "{}")
            except json.JSONDecodeError:
                # Keep the broken text: the caller's validation reports it back to the model.
                arguments = {"__invalid_json__": (function.arguments or "")[:500]}
            calls.append(ToolCall(
                id=call.id or f"call_{uuid.uuid4().hex[:12]}",
                name=function.name,
                arguments=arguments if isinstance(arguments, dict) else {"__invalid_json__": str(arguments)[:500]},
            ))
        usage = response.usage
        return ToolCompletion(
            text=(message.content or "") if message else "",
            tool_calls=calls,
            tokens_in=usage.prompt_tokens if usage else 0,
            tokens_out=usage.completion_tokens if usage else 0,
        )

    async def classify(self, model: str, text: str) -> Completion:
        # Groq serves Prompt Guard through the chat endpoint: exactly ONE user message, and the
        # reply's content is the score. No temperature / max_tokens (it is not a chat model).
        return await self._complete(model, [ChatMessage(role="user", content=text)], {})

    async def _complete(self, model: str, messages: Sequence[ChatMessage], params: dict[str, Any]) -> Completion:
        try:
            response = await self._client.chat.completions.create(
                model=model, messages=self._to_messages(model, messages), **params  # type: ignore[call-overload]
            )
        except (openai.APIStatusError, openai.APIConnectionError) as exc:
            raise self._error(exc, model) from exc
        text = (response.choices[0].message.content or "") if response.choices else ""
        usage = response.usage
        return Completion(
            text=text,
            tokens_in=usage.prompt_tokens if usage else 0,
            tokens_out=usage.completion_tokens if usage else 0,
        )

    async def stream(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[Completion]:
        tokens_in = tokens_out = 0
        try:
            response_stream = await self._client.chat.completions.create(
                model=model,
                messages=self._to_messages(model, messages),  # type: ignore[arg-type]
                stream=True,
                stream_options={"include_usage": True},  # last chunk carries token usage
                **self._params(temperature, max_tokens),
            )
            async for chunk in response_stream:
                usage = chunk.usage or getattr(getattr(chunk, "x_groq", None), "usage", None)
                if usage is not None:
                    tokens_in, tokens_out = usage.prompt_tokens, usage.completion_tokens
                if chunk.choices and chunk.choices[0].delta.content:
                    yield Completion(text=chunk.choices[0].delta.content)
        except (openai.APIStatusError, openai.APIConnectionError) as exc:
            raise self._error(exc, model) from exc
        yield Completion(tokens_in=tokens_in, tokens_out=tokens_out)

    async def aclose(self) -> None:
        await self._client.close()


def _retry_after(headers: Any) -> float | None:
    value = headers.get("retry-after") if headers is not None else None
    try:
        return float(value) if value else None
    except ValueError:
        return None  # an HTTP date; rare for these APIs, so we use the default cooldown


def _short_message(exc: openai.APIStatusError) -> str:
    """Error message without echoing request content."""
    body = exc.body
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:300]
    return str(exc.message)[:300] if exc.message else f"HTTP {exc.status_code}"
