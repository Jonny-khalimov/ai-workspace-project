"""The LLM gateway: the ONLY thing the rest of the app uses to talk to LLMs.

For each call it:
  1. picks the task chain (answer / fast / json / vision),
  2. skips models that can't take the call (capabilities, cooldown, circuit
     breaker, daily cap, local rate limit),
  3. calls the model with a timeout, retrying temporary errors with backoff,
  4. falls back to the next model if this one keeps failing,
  5. records usage, cost, a structured log line and a trace.

Step 13: every model ATTEMPT also becomes one llm_calls row (queued, written in batches by
UsageRecorder, never slowing the call), and daily quota counters live in PostgreSQL (PgQuota) so
they survive restarts and are shared by all processes. Both are attached with attach_database();
without it (tests, offline tools) they stay in memory.
"""

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Any

from fastapi import Request
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from app.config import Settings
from core.llm.base import LLMProvider
from core.llm.catalog import MODEL_CATALOG, get_spec
from core.llm.chains import GEMINI, GROQ, OPENROUTER, TASKS, ModelRef, build_chains, validate_chains
from core.llm.errors import (
    AllModelsFailedError,
    AllProvidersBusyError,
    AuthError,
    ClassifierOutputError,
    EmbeddingError,
    JSONOutputError,
    LLMConfigError,
    LLMError,
    NotSupported,
    ProviderError,
    ProviderTimeoutError,
    RateLimitedError,
    TransientError,
)
from core.llm.limits import Clock, ModelState, RateLimiter, TokenBudget
from core.llm.pricing import MIN_BILLED_AUDIO_S, estimate_audio_cost_usd, estimate_cost_usd
from core.llm.quota import InMemoryQuota, PgQuota, QuotaStore, quota_day, seconds_until_reset
from core.llm.providers.fake import (
    FAKE,
    FAKE_CHAT_MODEL,
    FAKE_EMBEDDING_MODEL,
    FAKE_GUARD_MODEL,
    FAKE_STT_MODEL,
    FakeProvider,
)
from core.llm.providers.gemini import GeminiProvider
from core.llm.providers.openai_compatible import OpenAICompatibleProvider
from core.llm.types import (
    AudioInput,
    ChatMessage,
    ClassifyResult,
    Completion,
    EmbeddingResult,
    EmbedTask,
    JSONResult,
    LLMResponse,
    StreamChunk,
    SttCompletion,
    Task,
    ToolCompletion,
    ToolResponse,
    ToolSpec,
    TranscriptionResponse,
)
from core.db import DbPool
from core.observability.prometheus import observe_llm_call
from core.observability.request_context import get_request_id
from core.observability.tracing import CallTrace, NoopTracer, Tracer, TraceSpan, create_tracer
from core.observability.usage import (
    NullUsageSink,
    PgUsageWriter,
    UsageRecord,
    UsageRecorder,
    UsageSink,
    current_usage,
)
from core.tokens import estimate_tokens

logger = logging.getLogger("core.llm")

# Gemini counts 32 tokens per second of audio (docs, checked 2026-12-15).
AUDIO_TOKENS_PER_S = 32
# Gemini bills an image as 768x768 tiles of 258 tokens (docs, checked 2026-12-16): a page of
# 1500x2000 pixels has 6 tiles.
IMAGE_TOKENS = 6 * 258

type Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class GatewayPolicy:
    # We have several models, so failing fast and falling back beats waiting.
    timeout_s: float = 30.0  # per model call (generate / json / one embed batch)
    stream_first_token_timeout_s: float = 15.0  # stream: no first token by then = next model
    request_deadline_s: float = 60.0  # total budget for one gateway request
    max_attempts: int = 2  # per model: 1 try + 1 short retry (429/5xx only, never timeouts)
    backoff_initial_s: float = 1.0
    backoff_max_s: float = 2.0
    backoff_jitter_s: float = 0.5
    max_retry_wait_s: float = 2.0  # never wait longer than this before retrying the same model
    default_cooldown_s: float = 60.0  # after a 429 without Retry-After
    circuit_failures: int = 3  # consecutive 5xx/timeouts that open the breaker
    circuit_open_s: float = 30.0
    max_rate_wait_s: float = 10.0  # chat: longest wait for our own RPM/TPM limits, else next model
    max_embed_wait_s: float = 65.0  # embeddings have no fallback, so a batch waits for the next minute
    daily_cap_ratio: float = 0.95  # stop at 95% of a daily limit, keep a margin
    embed_batch_size: int = 100  # Gemini batch embed limit


@dataclass(frozen=True)
class Needs:
    """What a call requires from a model."""

    tokens: int = 0  # prompt + max output: must fit the context window
    prompt_tokens: int = 0  # booked against the per-minute token budget before the call
    vision: bool = False
    audio: bool = False  # a chat model must listen to the attached recording
    json: bool = False
    tools: bool = False
    stt_seconds: int = 0  # speech-to-text: seconds booked against the hourly and daily audio limits


class LocalLimitError(LLMError):
    """Our own rate limiter says this model is busy for too long."""


def _messages_chars(messages: Sequence[ChatMessage]) -> int:
    return sum(len(m.content) for m in messages)


class LLMGateway:
    def __init__(
        self,
        *,
        providers: Mapping[str, LLMProvider],
        chains: Mapping[Task, Sequence[ModelRef]],
        embedding: ModelRef | None,
        embedding_dim: int,
        policy: GatewayPolicy | None = None,
        tracer: Tracer | None = None,
        disabled_providers: Sequence[str] = (),
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        today: Callable[[str], date] = quota_day,
        quota: QuotaStore | None = None,
        usage_sink: UsageSink | None = None,
    ) -> None:
        validate_chains(chains, list(providers))
        self.providers = dict(providers)
        self.chains = {task: list(chain) for task, chain in chains.items()}
        self.embedding = embedding
        self.embedding_dim = embedding_dim
        self.policy = policy or GatewayPolicy()
        self.tracer: Tracer = tracer or NoopTracer()
        self.disabled_providers = list(disabled_providers)
        self._clock = clock
        self._sleep = sleep
        self._today = today  # provider -> today's date in that provider's quota-reset timezone
        self.quota: QuotaStore = quota or InMemoryQuota()
        self.usage_sink: UsageSink = usage_sink or NullUsageSink()
        self._states: dict[str, ModelState] = {}
        self._backoff = wait_exponential_jitter(
            initial=self.policy.backoff_initial_s,
            max=self.policy.backoff_max_s,
            jitter=self.policy.backoff_jitter_s,
        )

    # ------------------------------------------------------------------ setup

    @classmethod
    def from_settings(cls, settings: Settings) -> "LLMGateway":
        if settings.llm_mode == "fake":
            return cls.fake(embedding_dim=settings.embedding_dim, tracer=create_tracer(settings))
        providers: dict[str, LLMProvider] = {}
        models: dict[str, list[str]] = {}
        disabled: list[str] = []

        if settings.gemini_api_key:
            providers[GEMINI] = GeminiProvider(settings.gemini_api_key.get_secret_value())
            models[GEMINI] = settings.gemini_model
        else:
            disabled.append(GEMINI)

        # Every OpenAI-compatible vendor is just (name, key, base_url, models).
        for name, key, base_url, model_ids in [
            (GROQ, settings.groq_api_key, settings.groq_base_url, settings.groq_model),
            (OPENROUTER, settings.openrouter_api_key, settings.openrouter_base_url, settings.openrouter_model),
        ]:
            if key and model_ids:
                vision = frozenset(m for m in model_ids if get_spec(m).supports_vision)
                providers[name] = OpenAICompatibleProvider(
                    name=name, api_key=key.get_secret_value(), base_url=base_url, vision_models=vision
                )
                models[name] = model_ids
            else:
                disabled.append(name)

        for model_ids in models.values():
            for model in model_ids:
                if model not in MODEL_CATALOG:
                    logger.warning("llm_unknown_model model=%s using conservative default capabilities", model)

        embedding = (
            ModelRef(GEMINI, settings.gemini_embedding_model, get_spec(settings.gemini_embedding_model))
            if GEMINI in providers
            else None
        )
        if embedding is None:
            raise LLMConfigError("Embeddings need GEMINI_API_KEY (there is no embedding fallback).")

        # Step 11: the prompt-injection guard (a classifier) runs on Groq when its key is set.
        guard = {GROQ: settings.groq_guard_model} if GROQ in providers and settings.groq_guard_model else {}
        # Feature 3: Whisper also runs on Groq. Without the key, meetings can't be transcribed.
        stt = {GROQ: settings.groq_stt_model} if GROQ in providers else {}
        if not stt:
            logger.warning("llm_stt_disabled (needs GROQ_API_KEY): meetings can't be transcribed")
        if settings.groq_guard_model and not guard:
            logger.warning("llm_guard_disabled (needs GROQ_API_KEY): documents will stay 'scan pending'")

        return cls(
            providers=providers,
            chains=build_chains(models, guard, stt),
            embedding=embedding,
            embedding_dim=settings.embedding_dim,
            policy=GatewayPolicy(
                timeout_s=settings.llm_timeout_s,
                stream_first_token_timeout_s=settings.llm_stream_first_token_timeout_s,
                request_deadline_s=settings.llm_request_deadline_s,
                max_attempts=settings.llm_max_attempts,
            ),
            tracer=create_tracer(settings),
            disabled_providers=disabled,
        )

    @classmethod
    def fake(cls, *, embedding_dim: int = 768, tracer: Tracer | None = None) -> "LLMGateway":
        """LLM_MODE=fake (Step 14): every task, the guard and embeddings use the offline
        FakeProvider. Same gateway code path (chains, limits, usage rows, tracing) as real mode."""
        chat, guard, stt, embedding = (ModelRef(FAKE, m, get_spec(m)) for m in (
            FAKE_CHAT_MODEL, FAKE_GUARD_MODEL, FAKE_STT_MODEL, FAKE_EMBEDDING_MODEL))
        chains: dict[Task, list[ModelRef]] = {task: [chat] for task in TASKS}
        chains["guard"], chains["stt"] = [guard], [stt]
        logger.warning("llm_fake_mode every LLM call is answered by the offline FakeProvider (not for production)")
        return cls(
            providers={FAKE: FakeProvider()},
            chains=chains,
            embedding=embedding,
            embedding_dim=embedding_dim,
            tracer=tracer,
            disabled_providers=[GEMINI, GROQ, OPENROUTER],
        )

    def attach_database(
        self,
        pool: DbPool,
        *,
        usage_batch_size: int = 50,
        usage_flush_interval_s: float = 2.0,
        quota_cache_s: float = 3.0,
    ) -> None:
        """Persist usage rows (llm_calls) and share daily quota counters through PostgreSQL.
        Called by the API at startup and by scripts that make real LLM calls."""
        self.quota = PgQuota(pool, cache_ttl_s=quota_cache_s)
        self.usage_sink = UsageRecorder(
            PgUsageWriter(pool), batch_size=usage_batch_size, flush_interval_s=usage_flush_interval_s
        )

    async def aclose(self) -> None:
        """Flush queued usage rows and quota deltas BEFORE the pool closes, then the rest."""
        await self.usage_sink.aclose()
        await self.quota.aclose()
        self.tracer.flush()
        for provider in self.providers.values():
            await provider.aclose()

    # ----------------------------------------------------------- public API

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        task: Task = "answer",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        def call(ref: ModelRef) -> Awaitable[Completion]:
            return self.providers[ref.provider].generate(
                ref.model, messages, temperature=temperature, max_tokens=max_tokens
            )

        return await self._complete(messages, task, "generate", call, max_tokens, json_mode=False)

    async def generate_json[T: BaseModel](
        self,
        messages: Sequence[ChatMessage],
        schema: type[T],
        *,
        task: Task = "json",
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_s: float | None = None,
        max_wait_s: float | None = None,
    ) -> JSONResult[T]:
        """Return a validated `schema` instance. On invalid output, retry ONCE with the error, then raise.

        Background jobs may pass a longer `timeout_s` per call and `max_wait_s` (how long to wait
        for our per-minute limits); a user's request keeps the fast defaults."""
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        instruction = ChatMessage(
            role="system",
            content=f"Respond with ONLY a JSON object (no markdown) that matches this JSON Schema:\n{schema_json}",
        )
        attempt_messages: list[ChatMessage] = [instruction, *messages]
        # The deadline is shared by the repair attempt.
        deadline = self._clock() + self.policy.request_deadline_s
        if timeout_s is not None or max_wait_s is not None:
            deadline = self._clock() + 2 * ((timeout_s or self.policy.timeout_s) + (max_wait_s or 0.0))

        for attempt in (1, 2):
            msgs = list(attempt_messages)

            def call(ref: ModelRef, msgs: list[ChatMessage] = msgs) -> Awaitable[Completion]:
                return self.providers[ref.provider].generate_json(
                    ref.model, msgs, schema, temperature=temperature, max_tokens=max_tokens
                )

            response = await self._complete(msgs, task, "json", call, max_tokens, json_mode=True, deadline=deadline,
                                            timeout_s=timeout_s, max_wait_s=max_wait_s)
            try:
                data = schema.model_validate_json(_strip_code_fence(response.text))
                return JSONResult[schema](data=data, response=response)  # type: ignore[valid-type]
            except ValidationError as err:
                error_summary = _short_validation_error(err)
                logger.info("llm_json_invalid attempt=%d model=%s error=%s", attempt, response.model, error_summary)
                if attempt == 2:
                    raise JSONOutputError(
                        f"Model returned invalid JSON for {schema.__name__} twice. Last error: {error_summary}"
                    ) from err
                attempt_messages += [
                    ChatMessage(role="assistant", content=response.text[:4000]),
                    ChatMessage(
                        role="user",
                        content=f"Your previous output was invalid: {error_summary}. "
                        "Reply again with ONLY the corrected JSON object.",
                    ),
                ]
        raise AssertionError("unreachable")

    async def generate_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        *,
        task: Task = "agent",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ToolResponse:
        """One model turn that may ask for tool calls (Step 10).

        Same chain logic as every other call: models without `supports_tools` are skipped,
        then retries, cooldowns, rate limits, fallback and tracing. The tool calls come back
        normalized (id, name, arguments dict); the CALLER validates the arguments before
        running anything, because a model can always produce wrong arguments.
        """
        completions: list[ToolCompletion] = []

        async def call(ref: ModelRef) -> Completion:
            completion = await self.providers[ref.provider].generate_with_tools(
                ref.model, messages, tools, temperature=temperature, max_tokens=max_tokens
            )
            completions.append(completion)
            return completion

        tool_chars = sum(len(json.dumps(t.parameters)) + len(t.description) for t in tools)
        response = await self._complete(
            messages, task, "tools", call, max_tokens, json_mode=False, tools=True, extra_prompt_chars=tool_chars
        )
        calls = completions[-1].tool_calls if completions else []
        return ToolResponse(**response.model_dump(), tool_calls=list(calls))

    async def classify(self, text: str, *, task: Task = "guard", max_wait_s: float | None = None) -> ClassifyResult:
        """Score ONE text with the task's classifier (Step 11: Prompt Guard -> injection probability).

        Same chain logic as every call (limits, retries, cooldown, tracing; the text itself is
        never logged or traced). `max_wait_s`: how long to wait for our own per-minute limits
        before giving up (a background scan can wait; a request should not).
        """
        if not self.chains.get(task):
            raise AllModelsFailedError(task, ["no classifier model is configured for this task"])

        def call(ref: ModelRef) -> Awaitable[Completion]:
            return self.providers[ref.provider].classify(ref.model, text)

        messages = [ChatMessage(role="user", content=text)]
        response = await self._complete(messages, task, "classify", call, None, json_mode=False, max_wait_s=max_wait_s)
        try:
            score = float(response.text.strip())
        except ValueError as err:
            raise ClassifierOutputError(f"{response.model} returned a non-numeric score") from err
        return ClassifyResult(
            score=min(1.0, max(0.0, score)), provider=response.provider, model=response.model,
            latency_ms=response.latency_ms,
        )

    async def transcribe(
        self,
        audio: AudioInput,
        *,
        language: str | None = None,
        timeout_s: float = 120.0,
        max_wait_s: float | None = None,
    ) -> TranscriptionResponse:
        """Speech to text (Feature 3): segments with timestamps, from the "stt" chain (Whisper).

        Besides requests, the free tier limits SECONDS OF AUDIO per hour and per day. If every
        model is at such a limit, AllModelsFailedError.retry_after_s says when to try again, so the
        meeting job pauses and continues later instead of failing.
        """
        if not self.chains.get("stt"):
            raise AllModelsFailedError("stt", ["no speech-to-text model is configured (needs GROQ_API_KEY)"])
        results: list[SttCompletion] = []

        async def call(ref: ModelRef) -> Completion:
            result = await self.providers[ref.provider].transcribe(ref.model, audio, language=language)
            result.audio_seconds = audio.duration_s
            results.append(result)
            return result

        needs = Needs(stt_seconds=math.ceil(max(audio.duration_s, MIN_BILLED_AUDIO_S)))
        try:
            response = await self._complete(
                [], "stt", "transcribe", call, None, json_mode=False, needs=needs, timeout_s=timeout_s,
                max_wait_s=max_wait_s, deadline=self._clock() + 2 * timeout_s + (max_wait_s or 0.0),
            )
        except AllModelsFailedError as err:
            waits = [self._stt_wait(ref, needs) for ref in self.chains["stt"]]
            blocked = [w for w in waits if w]
            # A model that is free again and still failed has a real problem: no "just wait" advice.
            err.retry_after_s = min(blocked) if blocked and all(w != 0.0 for w in waits) else None
            raise
        result = results[-1]
        return TranscriptionResponse(**response.model_dump(), segments=result.segments, language=result.language)

    def _stt_wait(self, ref: ModelRef, needs: Needs) -> float | None:
        """Seconds until `ref` may take this audio: 0 = now, None = never (file too long)."""
        state, now = self._state(ref), self._clock()
        hour = state.audio_budget.wait_for(needs.stt_seconds)
        if hour is None:
            return None
        day = seconds_until_reset(ref.provider) if "daily" in (self._skip_reason(ref, needs) or "") else 0.0
        return max(hour, day, state.cooldown_until - now, state.circuit_open_until - now, 0.0)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        task: Task = "answer",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Stream text pieces, then a final chunk (done=True) with usage.

        Fallback is only possible BEFORE the first piece arrives: once text has
        been sent to the user we cannot switch to another model mid-answer.
        """
        needs = self._needs(messages, task, max_tokens, json_mode=False)
        trace = CallTrace(task=task, operation="stream", input_chars=_messages_chars(messages))
        span = self.tracer.start(trace)
        started = self._clock()

        async def open_stream(ref: ModelRef) -> tuple[Completion, AsyncIterator[Completion]]:
            iterator = self.providers[ref.provider].stream(
                ref.model, messages, temperature=temperature, max_tokens=max_tokens
            )
            try:
                first = await anext(iterator)
            except BaseException:
                await _aclose(iterator)
                raise
            return first, iterator

        deadline = started + self.policy.request_deadline_s  # applies until the first token arrives
        try:
            (first, iterator), ref = await self._run_chain(
                task, needs, open_stream, trace, deadline,
                timeout_s=self.policy.stream_first_token_timeout_s,
            )
        except LLMError as err:
            self._finish(trace, span, started, error=err)
            raise

        fallback = ref.key != self.chains[task][0].key
        tokens_in = tokens_out = 0
        streamed: list[str] = []
        try:
            piece: Completion | None = first
            while piece is not None:
                tokens_in, tokens_out = max(tokens_in, piece.tokens_in), max(tokens_out, piece.tokens_out)
                if piece.text:
                    streamed.append(piece.text)
                    yield StreamChunk(text=piece.text, provider=ref.provider, model=ref.model, fallback_used=fallback)
                try:
                    async with asyncio.timeout(self.policy.timeout_s):  # idle timeout between pieces
                        piece = await anext(iterator)
                except StopAsyncIteration:
                    piece = None
        except TimeoutError as exc:
            err = ProviderTimeoutError(
                f"stream stalled (no text for {self.policy.timeout_s:.0f}s)", provider=ref.provider, model=ref.model
            )
            self._record_attempt(trace, ref, "timeout", fallback=fallback, error=err)
            self._finish(trace, span, started, error=err)
            raise err from exc
        except LLMError as err:
            self._record_attempt(trace, ref, "error", fallback=fallback, error=err)
            self._finish(trace, span, started, error=err)
            raise
        except (GeneratorExit, asyncio.CancelledError):
            # The user pressed Stop (the consumer closed us or the task was cancelled). The
            # provider still generated (and would bill) the text so far: record it as "stopped"
            # with ESTIMATED tokens, and end the trace properly instead of leaving it open.
            est_in = max(tokens_in, needs.prompt_tokens)
            est_out = max(tokens_out, estimate_tokens("".join(streamed)))
            self._record_tokens(ref, est_in + est_out, booked=needs.prompt_tokens)
            trace.stopped = True
            trace.provider, trace.model, trace.fallback_used = ref.provider, ref.model, fallback
            trace.tokens_in, trace.tokens_out = est_in, est_out
            trace.estimated_cost_usd = estimate_cost_usd(ref.model, est_in, est_out)
            self._record_attempt(
                trace, ref, "stopped", fallback=fallback, tokens_in=est_in, tokens_out=est_out,
                cost=trace.estimated_cost_usd, metadata={"tokens_estimated": True},
            )
            self._finish(trace, span, started)
            raise
        finally:
            await _aclose(iterator)

        response = self._make_response(Completion(tokens_in=tokens_in, tokens_out=tokens_out), ref, task, started)
        self._record_tokens(ref, tokens_in + tokens_out, booked=needs.prompt_tokens)
        self._finish(trace, span, started, response=response)
        yield StreamChunk(
            provider=ref.provider,
            model=ref.model,
            done=True,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=response.latency_ms,
            estimated_cost_usd=response.estimated_cost_usd,
            fallback_used=fallback,
        )

    async def embed(self, texts: Sequence[str], *, task: EmbedTask = "document") -> EmbeddingResult:
        """Embed texts in batches. `task` picks the right embedding type for documents vs queries.

        No fallback: vectors from two different models live in different spaces
        and can't be compared, so mixing them would silently break search.
        """
        if self.embedding is None:
            raise EmbeddingError("No embedding model configured (needs GEMINI_API_KEY).")
        ref = self.embedding
        provider = self.providers[ref.provider]
        trace = CallTrace(task=f"embed_{task}", operation="embed", input_chars=sum(len(t) for t in texts))
        span = self.tracer.start(trace)
        started = self._clock()
        trace.attempted.append(ref.key)

        vectors: list[list[float]] = []
        try:
            for batch in self.embed_batches(texts):
                batch_tokens = sum(estimate_tokens(t) for t in batch)
                await self.quota.refresh(ref.provider, ref.model, self._today(ref.provider))
                skip = self._skip_reason(ref, Needs())
                if skip:
                    raise EmbeddingError(
                        f"Embedding model {ref.model} is unavailable ({skip}). There is no fallback.",
                        quota="cooldown" in skip or "daily" in skip,
                    )
                try:
                    # If this batch would exceed this minute's token budget, it WAITS (no fallback).
                    batch_vectors = await self._call_model(
                        ref,
                        partial(provider.embed, ref.model, batch, task=task, dim=self.embedding_dim),
                        trace,
                        tokens=batch_tokens,
                        max_wait_s=self.policy.max_embed_wait_s,
                    )
                except (ProviderError, LocalLimitError, NotSupported) as err:
                    quota = isinstance(err, (RateLimitedError, LocalLimitError))
                    raise EmbeddingError(f"Embedding with {ref.model} failed: {err}", quota=quota) from err
                vectors.extend(batch_vectors)
            for vector in vectors:
                if len(vector) != self.embedding_dim:
                    raise EmbeddingError(f"Expected {self.embedding_dim} dims from {ref.model}, got {len(vector)}.")
        except LLMError as err:
            self._finish(trace, span, started, error=err)
            raise

        tokens = sum(estimate_tokens(t) for t in texts)  # the embed API does not return usage
        self._record_tokens(ref, tokens, booked=tokens)
        response = self._make_response(Completion(tokens_in=tokens), ref, trace.task, started)
        self._finish(trace, span, started, response=response)
        return EmbeddingResult(vectors=vectors, model=ref.model, dim=self.embedding_dim)

    def embed_batches(self, texts: Sequence[str]) -> list[list[str]]:
        """Split texts into batches of at most `embed_batch_size` texts AND at most
        `tpm` estimated tokens, so every batch can fit into one minute's budget.

        Public so callers can embed (and SAVE) one batch at a time: if batch 3 fails,
        batches 1-2 are already stored (resumable embedding)."""
        tpm = self.embedding.spec.tokens_per_minute if self.embedding else None
        batches: list[list[str]] = []
        current: list[str] = []
        current_tokens = 0
        for text in texts:
            tokens = estimate_tokens(text)
            too_many = len(current) >= self.policy.embed_batch_size
            too_big = tpm is not None and current_tokens + tokens > tpm
            if current and (too_many or too_big):
                batches.append(current)
                current, current_tokens = [], 0
            current.append(text)
            current_tokens += tokens
        if current:
            batches.append(current)
        return batches

    def status(self) -> dict[str, Any]:
        """Health and usage per provider+model (for GET /dev/llm/providers)."""
        now = self._clock()
        refs: dict[str, ModelRef] = {}
        for chain in self.chains.values():
            refs.update({ref.key: ref for ref in chain})
        if self.embedding:
            refs[self.embedding.key] = self.embedding

        models = []
        for key, ref in refs.items():
            state = self._state(ref)
            usage = self.quota.usage(ref.provider, ref.model, self._today(ref.provider))
            if state.cooldown_until > now:
                health = "cooldown"
            elif state.circuit_open_until > now:
                health = "circuit_open"
            else:
                health = "healthy"
            models.append(
                {
                    "provider": ref.provider,
                    "model": ref.model,
                    "health": health,
                    "available_in_s": round(max(state.cooldown_until, state.circuit_open_until, now) - now, 1),
                    "requests_today": usage.requests,
                    "tokens_today": usage.tokens,
                    "tokens_this_minute": state.token_budget.used(),
                    "audio_seconds_today": round(usage.audio_seconds, 1),
                    "audio_seconds_this_hour": state.audio_budget.used(),
                    "limits": {
                        "rpm": ref.spec.rpm,
                        "tokens_per_minute": ref.spec.tokens_per_minute,
                        "requests_per_day": ref.spec.requests_per_day,
                        "tokens_per_day": ref.spec.tokens_per_day,
                        "audio_seconds_per_hour": ref.spec.audio_seconds_per_hour,
                        "audio_seconds_per_day": ref.spec.audio_seconds_per_day,
                    },
                    "successes_total": state.successes_total,
                    "errors_total": state.errors_total,
                    "last_error": state.last_error,
                    "tasks": [t for t in TASKS if any(r.key == key for r in self.chains.get(t, []))],
                }
            )
        return {
            "providers": [{"name": n, "enabled": True} for n in self.providers]
            + [{"name": n, "enabled": False} for n in self.disabled_providers],
            "chains": {task: [r.key for r in chain] for task, chain in self.chains.items()},
            "embedding": {"model": self.embedding.model if self.embedding else None, "dim": self.embedding_dim},
            "tracing": "langfuse" if self.tracer.enabled else "off",
            "models": models,
        }

    # ------------------------------------------------------------- internals

    async def _complete(
        self,
        messages: Sequence[ChatMessage],
        task: Task,
        operation: str,
        call: Callable[[ModelRef], Awaitable[Completion]],
        max_tokens: int | None,
        *,
        json_mode: bool,
        deadline: float | None = None,
        tools: bool = False,
        extra_prompt_chars: int = 0,
        max_wait_s: float | None = None,
        timeout_s: float | None = None,
        needs: Needs | None = None,
    ) -> LLMResponse:
        needs = needs or self._needs(messages, task, max_tokens, json_mode=json_mode, tools=tools,
                                     extra_prompt_chars=extra_prompt_chars)
        trace = CallTrace(task=task, operation=operation, input_chars=_messages_chars(messages))
        span = self.tracer.start(trace)
        started = self._clock()
        if deadline is None:
            deadline = started + self.policy.request_deadline_s
            if max_wait_s is not None:  # a background job may wait for the next minute's budget
                deadline = max(deadline, started + max_wait_s + self.policy.timeout_s)
        try:
            completion, ref = await self._run_chain(task, needs, call, trace, deadline, timeout_s=timeout_s,
                                                    max_wait_s=max_wait_s)
        except LLMError as err:
            self._finish(trace, span, started, error=err)
            raise
        self._record_tokens(ref, completion.tokens_in + completion.tokens_out, booked=needs.prompt_tokens,
                            audio_seconds=float(needs.stt_seconds))
        response = self._make_response(completion, ref, task, started)
        self._finish(trace, span, started, response=response)
        return response

    def _needs(
        self,
        messages: Sequence[ChatMessage],
        task: Task,
        max_tokens: int | None,
        *,
        json_mode: bool,
        tools: bool = False,
        extra_prompt_chars: int = 0,
    ) -> Needs:
        # Tool calls in the history and the tool schemas are part of the prompt too.
        chars = extra_prompt_chars + sum(
            len(json.dumps(c.arguments, ensure_ascii=False)) for m in messages for c in m.tool_calls
        )
        prompt_tokens = sum(estimate_tokens(m.content) for m in messages) + (chars // 3)
        prompt_tokens += math.ceil(sum(a.duration_s for m in messages for a in m.audio) * AUDIO_TOKENS_PER_S)
        prompt_tokens += IMAGE_TOKENS * sum(len(m.images) for m in messages)
        return Needs(
            tokens=prompt_tokens + (max_tokens or 0),
            prompt_tokens=prompt_tokens,
            vision=task in ("vision", "vision_extract") or any(m.images for m in messages),
            audio=any(m.audio for m in messages),
            json=json_mode,
            tools=tools,
        )

    def _state(self, ref: ModelRef) -> ModelState:
        if ref.key not in self._states:
            self._states[ref.key] = ModelState(
                limiter=RateLimiter(ref.spec.rpm, self._clock),
                token_budget=TokenBudget(ref.spec.tokens_per_minute, self._clock),
                audio_budget=TokenBudget(ref.spec.audio_seconds_per_hour, self._clock, window_s=3600.0),
            )
        return self._states[ref.key]

    def _skip_reason(self, ref: ModelRef, needs: Needs) -> str | None:
        """Why this model can't take the call right now (None = it can)."""
        spec, state, now = ref.spec, self._state(ref), self._clock()
        if needs.vision and not spec.supports_vision:
            return "no vision support"
        if needs.audio and not spec.supports_audio:
            return "no audio support"
        if needs.json and not spec.supports_json:
            return "no JSON support"
        if needs.tools and not spec.supports_tools:
            return "no tool support"
        if needs.tokens > spec.max_context_tokens:
            return f"prompt too long (~{needs.tokens} > {spec.max_context_tokens} tokens)"
        if spec.tokens_per_minute and needs.prompt_tokens > spec.tokens_per_minute:
            return f"prompt bigger than the per-minute token limit (~{needs.prompt_tokens} > {spec.tokens_per_minute})"
        if state.cooldown_until > now:
            return f"cooldown after 429, {state.cooldown_until - now:.0f}s left"
        if state.circuit_open_until > now:
            return f"circuit open after repeated errors, {state.circuit_open_until - now:.0f}s left"
        usage = self.quota.usage(ref.provider, ref.model, self._today(ref.provider))  # cached, no I/O
        ratio = self.policy.daily_cap_ratio
        if spec.requests_per_day and usage.requests >= math.floor(spec.requests_per_day * ratio):
            return f"daily request cap ({usage.requests}/{spec.requests_per_day})"
        if spec.tokens_per_day and usage.tokens + needs.tokens >= spec.tokens_per_day * ratio:
            return f"daily token cap ({usage.tokens}/{spec.tokens_per_day})"
        if spec.audio_seconds_per_day and usage.audio_seconds + needs.stt_seconds > spec.audio_seconds_per_day:
            # No 95% margin: one long piece is already 8% of the day, and Groq answers 429 anyway.
            return f"daily audio cap ({usage.audio_seconds:.0f}/{spec.audio_seconds_per_day} s)"
        return None

    async def _run_chain[R](
        self,
        task: Task,
        needs: Needs,
        call: Callable[[ModelRef], Awaitable[R]],
        trace: CallTrace,
        deadline: float,
        *,
        timeout_s: float | None = None,
        max_wait_s: float | None = None,
    ) -> tuple[R, ModelRef]:
        """Try each model of the chain in order; return the first success.

        Stops with AllProvidersBusyError when the request's total deadline runs out.
        """
        reasons: list[str] = []
        for ref in self.chains[task]:
            if self._clock() >= deadline:
                raise AllProvidersBusyError(task, self.policy.request_deadline_s, reasons)
            # Persistent daily counters: a DB round trip only when the few-second cache is stale.
            await self.quota.refresh(ref.provider, ref.model, self._today(ref.provider))
            skip = self._skip_reason(ref, needs)
            if skip:
                reasons.append(f"{ref.key} skipped: {skip}")
                continue
            trace.attempted.append(ref.key)
            try:
                result = await self._call_model(
                    ref, partial(call, ref), trace,
                    deadline=deadline, timeout_s=timeout_s, tokens=needs.prompt_tokens, max_wait_s=max_wait_s,
                    audio_seconds=needs.stt_seconds,
                )
            except (ProviderError, LocalLimitError, NotSupported) as err:
                if isinstance(err, AuthError):
                    logger.error("llm_auth_error %s (check the API key; not retried)", ref.key)
                reasons.append(f"{ref.key} failed: {type(err).__name__}: {err}")
                trace.errors.append(f"{ref.key}: {type(err).__name__}")
                continue
            return result, ref
        if self._clock() >= deadline:
            raise AllProvidersBusyError(task, self.policy.request_deadline_s, reasons)
        raise AllModelsFailedError(task, reasons)

    async def _call_model[R](
        self,
        ref: ModelRef,
        call: Callable[[], Awaitable[R]],
        trace: CallTrace,
        *,
        deadline: float | None = None,
        timeout_s: float | None = None,
        tokens: int = 0,
        max_wait_s: float | None = None,
        audio_seconds: int = 0,
    ) -> R:
        """Call one model with a timeout and at most one short retry.

        - timeout: NOT retried here; the error goes up and the chain moves on.
        - 429 / 5xx: one retry after <= max_retry_wait_s, if the deadline allows.
        - 400 / 401 / 403: never retried.
        """
        state = self._state(ref)
        per_call_s = timeout_s or self.policy.timeout_s

        def remaining() -> float:
            return math.inf if deadline is None else deadline - self._clock()

        async def one_attempt() -> R:
            # Our own limits: tokens per minute, then requests per minute. Wait if the wait
            # is short; otherwise give up on this model (chat falls back to the next one).
            max_wait = min(max_wait_s or self.policy.max_rate_wait_s, remaining())
            tpm_wait = state.token_budget.reserve(tokens, max_wait)
            if tpm_wait is None:
                raise LocalLimitError(
                    f"{ref.key} tokens-per-minute budget full (~{tokens} tokens, tpm={ref.spec.tokens_per_minute})"
                )
            rpm_wait = state.limiter.reserve(max_wait)
            if rpm_wait is None:
                raise LocalLimitError(f"{ref.key} local rate limit (rpm={ref.spec.rpm}) busy")
            audio_wait = state.audio_budget.reserve(audio_seconds, max_wait)
            if audio_wait is None:
                raise LocalLimitError(f"{ref.key} hourly audio limit ({ref.spec.audio_seconds_per_hour} s) reached")
            wait = max(tpm_wait, rpm_wait, audio_wait)
            if wait > 0:
                await self._sleep(wait)
            attempt_s = min(per_call_s, remaining())
            if attempt_s <= 0:
                raise ProviderTimeoutError("request deadline reached", provider=ref.provider, model=ref.model)
            self.quota.add(ref.provider, ref.model, self._today(ref.provider), requests=1)
            trace.attempts += 1
            trace.attempt_started = self._clock()
            try:
                async with asyncio.timeout(attempt_s):
                    result = await call()
            except TimeoutError as exc:
                err = ProviderTimeoutError(f"no answer within {attempt_s:.1f}s", provider=ref.provider, model=ref.model)
                if attempt_s >= per_call_s:  # only blame the model if it had its full time
                    self._on_failure(state, err)
                self._record_attempt(trace, ref, "timeout", error=err)
                raise err from exc
            except ProviderError as err:
                self._on_failure(state, err)
                self._record_attempt(trace, ref, "rate_limited" if isinstance(err, RateLimitedError) else "error",
                                     error=err)
                raise
            state.consecutive_failures = 0
            state.successes_total += 1
            return result

        def should_retry(exc: BaseException) -> bool:
            # Leave room for the wait AND the retried call inside the deadline.
            return self._should_retry(exc) and remaining() > self.policy.max_retry_wait_s + 1

        def count_retry(_: RetryCallState) -> None:
            trace.retries += 1

        retrying = AsyncRetrying(
            stop=stop_after_attempt(self.policy.max_attempts),
            retry=retry_if_exception(should_retry),
            wait=self._wait,
            sleep=self._sleep,
            before_sleep=count_retry,
            reraise=True,
        )
        try:
            return await retrying(one_attempt)
        except RateLimitedError as err:
            # Still rate limited: rest this model, let the chain move on.
            state.cooldown_until = self._clock() + (err.retry_after_s or self.policy.default_cooldown_s)
            raise

    def _should_retry(self, exc: BaseException) -> bool:
        """Retry only quick temporary problems (429, 5xx). Never timeouts or 400/401/403."""
        if not isinstance(exc, ProviderError) or not exc.retryable:
            return False
        if (exc.retry_after_s or 0) > self.policy.max_retry_wait_s:
            return False  # the provider asks for a long wait: better spent on the next model
        return True

    def _wait(self, retry_state: RetryCallState) -> float:
        """Short wait before the retry: Retry-After if sent, else backoff + jitter, capped."""
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, ProviderError) and exc.retry_after_s:
            return min(exc.retry_after_s, self.policy.max_retry_wait_s)
        return min(float(self._backoff(retry_state)), self.policy.max_retry_wait_s)

    def _on_failure(self, state: ModelState, err: ProviderError) -> None:
        state.errors_total += 1
        state.last_error = f"{type(err).__name__} (HTTP {err.status_code})"
        if isinstance(err, TransientError):
            state.consecutive_failures += 1
            if state.consecutive_failures >= self.policy.circuit_failures:
                state.circuit_open_until = self._clock() + self.policy.circuit_open_s
                state.consecutive_failures = 0

    def _record_tokens(self, ref: ModelRef, tokens: int, booked: int = 0, audio_seconds: float = 0.0) -> None:
        """Add real usage to today's counter; book any tokens above the estimate in the TPM window."""
        self.quota.add(ref.provider, ref.model, self._today(ref.provider), tokens=tokens,
                       audio_seconds=audio_seconds)
        self._state(ref).token_budget.add(tokens - booked)

    def _make_response(self, completion: Completion, ref: ModelRef, task: str, started: float) -> LLMResponse:
        chain = self.chains.get(task)  # type: ignore[call-overload]
        return LLMResponse(
            text=completion.text,
            provider=ref.provider,
            model=ref.model,
            tokens_in=completion.tokens_in,
            tokens_out=completion.tokens_out,
            latency_ms=int((self._clock() - started) * 1000),
            estimated_cost_usd=estimate_cost_usd(ref.model, completion.tokens_in, completion.tokens_out)
            + estimate_audio_cost_usd(ref.model, completion.audio_seconds),
            audio_seconds=completion.audio_seconds,
            fallback_used=bool(chain) and ref.key != chain[0].key,
        )

    def _record_attempt(
        self,
        trace: CallTrace,
        target: ModelRef | LLMResponse,
        status: str,
        *,
        fallback: bool | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost: float = 0.0,
        audio_seconds: float = 0.0,
        error: BaseException | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """One llm_calls row: added to the current UsageContext (per-answer totals), counted in
        Prometheus and queued for the database. Synchronous and cheap: never awaits I/O."""
        if fallback is None:
            chain = self.chains.get(trace.task)  # type: ignore[call-overload]
            fallback = bool(chain) and isinstance(target, ModelRef) and target.key != chain[0].key
        started = trace.attempt_started if trace.attempt_started is not None else self._clock()
        context = current_usage()
        row = UsageRecord(
            task="embed" if trace.operation == "embed" else trace.task,
            provider=target.provider,
            model=target.model,
            status=status,
            attempt=max(1, trace.attempts),
            fallback_used=bool(fallback),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=max(0, int((self._clock() - started) * 1000)),
            estimated_cost_usd=cost,
            audio_seconds=audio_seconds,
            request_id=get_request_id(),
            metadata={**(metadata or {}), **({"error": type(error).__name__} if error else {})},
            **(context.ids() if context else {}),
        )
        if context is not None:
            context.calls.append(row)
        try:
            observe_llm_call(row)
            self.usage_sink.record(row)
        except Exception:  # noqa: BLE001  (usage tracking must never break a call)
            logger.warning("llm_usage_record_failed", exc_info=True)

    def _finish(
        self,
        trace: CallTrace,
        span: TraceSpan,
        started: float,
        *,
        response: LLMResponse | None = None,
        error: LLMError | None = None,
    ) -> None:
        """One structured log line + one trace per call. No prompt text, no keys."""
        trace.latency_ms = int((self._clock() - started) * 1000)
        if response is not None:
            trace.provider, trace.model = response.provider, response.model
            trace.tokens_in, trace.tokens_out = response.tokens_in, response.tokens_out
            trace.estimated_cost_usd = response.estimated_cost_usd
            trace.fallback_used = response.fallback_used
        if error is not None:
            trace.ok = False
            trace.errors.append(f"{type(error).__name__}: {str(error)[:300]}")
        if response is not None:
            # The successful attempt (failed ones were recorded when they failed).
            self._record_attempt(
                trace, response, "ok", fallback=response.fallback_used, tokens_in=response.tokens_in,
                tokens_out=response.tokens_out, cost=response.estimated_cost_usd,
                audio_seconds=response.audio_seconds,
            )
        logger.log(
            logging.INFO if trace.ok else logging.WARNING,
            "llm_call %s",
            json.dumps(trace.as_dict(), ensure_ascii=False),
        )
        span.finish(trace)


async def _aclose(iterator: AsyncIterator[Any]) -> None:
    close = getattr(iterator, "aclose", None)
    if close is not None:
        await close()


def _strip_code_fence(text: str) -> str:
    """Some models wrap JSON in ```json ... ``` even when asked not to."""
    match = re.match(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", text, re.DOTALL)
    return match.group(1) if match else text.strip()


def _short_validation_error(err: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'root'}: {e['msg']}" for e in err.errors()[:5])


def get_llm_gateway(request: Request) -> LLMGateway:
    """FastAPI dependency: the one shared gateway created in the app's lifespan."""
    gateway: LLMGateway = request.app.state.llm_gateway
    return gateway
