"""Disk cache for EVERY LLM and embedding call of an evaluation, plus quota bookkeeping.

How it works
  - `CachingProvider` wraps a real provider (Gemini, Groq). Before calling the API it computes
    a key = sha256 of (model, operation, the exact prompt messages, JSON schema, temperature,
    max tokens / embedding task + dim). A hit returns the saved result instantly, for free.
    A miss calls the API and saves the result. So a rerun with the same settings costs nothing,
    and an interrupted run continues where it stopped.
  - Files: <cache root>/<model>/<key[:2]>/<key>.json  (one small JSON file per call). Plain files
    are easy to inspect, safe to copy, and a crash can never corrupt more than one entry
    (written to a temp file, then renamed).
  - Embeddings are cached PER TEXT, so a new chunking config only embeds chunks it has not
    seen before.

Quota
  - The gateway's own rate limiter would also slow down cache HITS (it runs before the call).
    `EvalGateway` therefore turns the gateway's per-minute limiter and daily counters off, and the
    caching provider applies the SAME free-tier numbers (core/llm/catalog.py) to real API calls only.
  - `UsageLedger` counts real calls per model per day (Pacific time, when Gemini resets) in
    <cache root>/usage/<date>.json, so several runs on one day share one budget. At 95% of a
    model's daily limit it refuses (like the gateway), the chain falls back or the run stops.

Call log
  - Every call (hit or miss) is appended to the current `call_log` (a contextvar the runner sets
    per question) with the ORIGINAL tokens and latency, so cached reruns report real usage.
"""

import asyncio
import contextvars
import hashlib
import json
import math
import os
import re
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.config import Settings
from core.llm.base import LLMProvider
from core.llm.catalog import get_spec
from core.llm.chains import GEMINI, GROQ, ModelRef, build_chains
from core.llm.errors import NotSupported, RateLimitedError
from core.llm.gateway import GatewayPolicy, LLMGateway, Needs
from core.llm.limits import Clock, ModelState, RateLimiter, TokenBudget
from core.llm.quota import quota_day
from core.llm.pricing import estimate_cost_usd
from core.llm.providers.gemini import GeminiProvider
from core.llm.providers.openai_compatible import OpenAICompatibleProvider
from core.llm.types import ChatMessage, Completion, EmbedTask, Task
from core.tokens import estimate_tokens

EVALS = Path(__file__).resolve().parent
CACHE_DIR = EVALS / ".cache"  # git-ignored: full experiments
# `--smoke` (online, real models) caches here. CI does NOT use it: `--smoke --offline` runs in fake
# LLM mode (Step 14), so this folder is git-ignored like .cache/.
SMOKE_CACHE_DIR = EVALS / "cache_smoke"
DAILY_CAP_RATIO = 0.95


# --- call log ------------------------------------------------------------------------------


@dataclass
class CallRecord:
    op: str  # generate | json | stream | embed
    model: str
    cached: bool
    tokens_in: int
    tokens_out: int
    latency_ms: int  # ORIGINAL latency (saved with the cache entry)
    elapsed_ms: int  # what it took now (≈0 for a hit)
    cost_usd: float

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


call_log: contextvars.ContextVar[list[CallRecord] | None] = contextvars.ContextVar("eval_call_log", default=None)


def _log(record: CallRecord) -> None:
    calls = call_log.get()
    if calls is not None:
        calls.append(record)


# --- the cache -----------------------------------------------------------------------------


def _slug(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model)


def cache_key(model: str, payload: dict[str, Any]) -> str:
    """sha256 of the model and the canonical JSON of everything that changes the output."""
    canonical = json.dumps({"model": model, **payload}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def messages_payload(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    return [
        {"role": m.role, "content": m.content, "name": m.name, "tool_call_id": m.tool_call_id,
         "tool_calls": [c.model_dump(exclude={"signature"}) for c in m.tool_calls]}
        for m in messages
    ]


class DiskCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.hits = 0
        self.misses = 0

    def path(self, model: str, key: str) -> Path:
        return self.root / _slug(model) / key[:2] / f"{key}.json"

    def get(self, model: str, key: str) -> dict[str, Any] | None:
        path = self.path(model, key)
        if not path.exists():
            return None
        try:
            value: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None  # a damaged entry is just a miss
        return value

    def contains(self, model: str, key: str) -> bool:
        return self.path(model, key).exists()

    def put(self, model: str, key: str, value: dict[str, Any]) -> None:
        path = self.path(model, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)  # atomic: readers never see half a file


# --- daily usage ledger --------------------------------------------------------------------


class UsageLedger:
    """Real API calls per model for one quota day, persisted as JSON."""

    def __init__(self, root: Path, today: Any = lambda: quota_day("gemini")) -> None:
        self.root = root / "usage"
        self._today = today

    def _path(self) -> Path:
        return self.root / f"{self._today().isoformat()}.json"

    def load(self) -> dict[str, dict[str, int]]:
        path = self._path()
        if not path.exists():
            return {}
        data: dict[str, dict[str, int]] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def used(self, model: str) -> dict[str, int]:
        return self.load().get(model, {"requests": 0, "tokens": 0})

    def add(self, model: str, requests: int, tokens: int) -> None:
        data = self.load()
        entry = data.setdefault(model, {"requests": 0, "tokens": 0})
        entry["requests"] += requests
        entry["tokens"] += tokens
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self._path())

    def remaining(self, model: str) -> int | None:
        rpd = get_spec(model).requests_per_day
        if rpd is None:
            return None
        return max(0, math.floor(rpd * DAILY_CAP_RATIO) - self.used(model)["requests"])


class QuotaExhaustedError(RateLimitedError):
    """Our ledger says this model's daily free quota (95%) is used up today."""


class CacheMissError(NotSupported):
    """Offline mode: the result is not in the cache and network calls are not allowed."""


# --- caching provider ----------------------------------------------------------------------


@dataclass
class _Limits:
    limiter: RateLimiter
    budget: TokenBudget


@dataclass
class CachingProvider(LLMProvider):
    inner: LLMProvider
    cache: DiskCache
    ledger: UsageLedger
    offline: bool = False
    clock: Clock = time.monotonic
    max_rate_wait_s: float = 120.0
    _limits: dict[str, _Limits] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def name(self) -> str:  # type: ignore[override]
        return self.inner.name

    # ---- quota for REAL calls only

    async def _acquire(self, model: str, tokens: int) -> None:
        if self.offline:
            raise CacheMissError(f"cache miss for {model} in offline mode (run once online to fill the cache)")
        remaining = self.ledger.remaining(model)
        if remaining is not None and remaining <= 0:
            raise QuotaExhaustedError(
                f"daily free quota used up today ({self.ledger.used(model)['requests']} requests)",
                provider=self.name, model=model, status_code=429, retry_after_s=3600,
            )
        spec = get_spec(model)
        async with self._lock:  # one booking at a time keeps the spacing exact
            limits = self._limits.setdefault(
                model, _Limits(RateLimiter(spec.rpm, self.clock), TokenBudget(spec.tokens_per_minute, self.clock))
            )
            tpm_wait = limits.budget.reserve(min(tokens, spec.tokens_per_minute or tokens), self.max_rate_wait_s)
            rpm_wait = limits.limiter.reserve(self.max_rate_wait_s)
        wait = max(tpm_wait or 0.0, rpm_wait or 0.0)
        if tpm_wait is None or rpm_wait is None:
            wait = self.max_rate_wait_s
        if wait > 0:
            await asyncio.sleep(wait)
        self.ledger.add(model, 1, tokens)

    def _record(self, op: str, model: str, entry: dict[str, Any], cached: bool, started: float) -> None:
        tokens_in, tokens_out = int(entry.get("tokens_in", 0)), int(entry.get("tokens_out", 0))
        _log(CallRecord(
            op=op, model=model, cached=cached, tokens_in=tokens_in, tokens_out=tokens_out,
            latency_ms=int(entry.get("latency_ms", 0)), elapsed_ms=int((time.perf_counter() - started) * 1000),
            cost_usd=estimate_cost_usd(model, tokens_in, tokens_out),
        ))

    async def _cached_completion(self, op: str, model: str, payload: dict[str, Any], prompt_tokens: int,
                                 call: Any) -> Completion:
        started = time.perf_counter()
        key = cache_key(model, {"op": op, **payload})
        entry = self.cache.get(model, key)
        if entry is not None:
            self.cache.hits += 1
            self._record(op, model, entry, True, started)
            return Completion(text=entry["text"], tokens_in=entry["tokens_in"], tokens_out=entry["tokens_out"])
        self.cache.misses += 1
        await self._acquire(model, prompt_tokens)
        t = time.perf_counter()
        completion: Completion = await call()
        entry = {"text": completion.text, "tokens_in": completion.tokens_in, "tokens_out": completion.tokens_out,
                 "latency_ms": int((time.perf_counter() - t) * 1000)}
        self.cache.put(model, key, entry)
        self._record(op, model, entry, False, started)
        return completion

    # ---- provider API

    async def generate(self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
                       max_tokens: int | None = None) -> Completion:
        payload = {"messages": messages_payload(messages), "temperature": temperature, "max_tokens": max_tokens}
        return await self._cached_completion(
            "generate", model, payload, _prompt_tokens(messages),
            lambda: self.inner.generate(model, messages, temperature=temperature, max_tokens=max_tokens),
        )

    async def generate_json(self, model: str, messages: Sequence[ChatMessage], schema: type[BaseModel], *,
                            temperature: float | None = None, max_tokens: int | None = None) -> Completion:
        payload = {"messages": messages_payload(messages), "schema": schema.model_json_schema(),
                   "temperature": temperature, "max_tokens": max_tokens}
        return await self._cached_completion(
            "json", model, payload, _prompt_tokens(messages),
            lambda: self.inner.generate_json(model, messages, schema, temperature=temperature, max_tokens=max_tokens),
        )

    async def stream(self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
                     max_tokens: int | None = None) -> AsyncIterator[Completion]:
        """A hit is replayed as one text piece + the final usage piece. A miss streams live and is
        saved only if it finished (a broken stream is never cached)."""
        started = time.perf_counter()
        payload = {"messages": messages_payload(messages), "temperature": temperature, "max_tokens": max_tokens}
        key = cache_key(model, {"op": "stream", **payload})
        entry = self.cache.get(model, key)
        if entry is not None:
            self.cache.hits += 1
            self._record("stream", model, entry, True, started)
            yield Completion(text=entry["text"])
            yield Completion(tokens_in=entry["tokens_in"], tokens_out=entry["tokens_out"])
            return
        self.cache.misses += 1
        await self._acquire(model, _prompt_tokens(messages))
        t = time.perf_counter()
        parts: list[str] = []
        tokens_in = tokens_out = 0
        async for piece in self.inner.stream(model, messages, temperature=temperature, max_tokens=max_tokens):
            parts.append(piece.text)
            tokens_in, tokens_out = max(tokens_in, piece.tokens_in), max(tokens_out, piece.tokens_out)
            yield piece
        entry = {"text": "".join(parts), "tokens_in": tokens_in, "tokens_out": tokens_out,
                 "latency_ms": int((time.perf_counter() - t) * 1000)}
        self.cache.put(model, key, entry)
        self._record("stream", model, entry, False, started)

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        """Per-text cache: only texts never embedded with this model/task/dim are sent."""
        started = time.perf_counter()
        keys = [cache_key(model, {"op": "embed", "task": task, "dim": dim, "text": t}) for t in texts]
        found: dict[int, list[float]] = {}
        for i, key in enumerate(keys):
            entry = self.cache.get(model, key)
            if entry is not None:
                found[i] = entry["vector"]
        missing = [i for i in range(len(texts)) if i not in found]
        self.cache.hits += len(found)
        self.cache.misses += len(missing)
        tokens = sum(estimate_tokens(texts[i]) for i in missing)
        latency = 0
        if missing:
            await self._acquire(model, tokens)
            t = time.perf_counter()
            vectors = [_round(v) for v in await self.inner.embed(model, [texts[i] for i in missing], task=task, dim=dim)]
            latency = int((time.perf_counter() - t) * 1000)
            for i, vector in zip(missing, vectors, strict=True):
                found[i] = vector
                self.cache.put(model, keys[i], {"vector": vector, "tokens_in": estimate_tokens(texts[i]),
                                                "latency_ms": latency})
        all_tokens = sum(estimate_tokens(t) for t in texts)
        self._record("embed", model, {"tokens_in": all_tokens, "tokens_out": 0, "latency_ms": latency},
                     not missing, started)
        return [found[i] for i in range(len(texts))]

    async def aclose(self) -> None:
        await self.inner.aclose()


def _round(vector: list[float]) -> list[float]:
    """6 decimals: half the file size, and cosine scores change only in the 6th decimal. Live and
    cached vectors are rounded the same way, so a rerun ranks exactly like the first run."""
    return [round(x, 6) for x in vector]


def _prompt_tokens(messages: Sequence[ChatMessage]) -> int:
    return sum(estimate_tokens(m.content) for m in messages)


# --- the eval gateway ---------------------------------------------------------------------


class EvalGateway(LLMGateway):
    """The real gateway (same chains, fallback, JSON repair, token budgets from the real model
    specs), with its per-minute limiter and daily counters switched off: the caching provider
    applies those limits to REAL calls only, so cache hits are never delayed."""

    def _state(self, ref: ModelRef) -> ModelState:
        if ref.key not in self._states:
            state = super()._state(ref)
            state.limiter = RateLimiter(None, self._clock)
            state.token_budget = TokenBudget(None, self._clock)
        return self._states[ref.key]

    def _skip_reason(self, ref: ModelRef, needs: Needs) -> str | None:
        unlimited = replace(ref, spec=replace(ref.spec, requests_per_day=None, tokens_per_day=None))
        return super()._skip_reason(unlimited, needs)


def provider_of(model: str) -> str:
    return GEMINI if model.startswith("gemini") else GROQ


EVAL_POLICY = GatewayPolicy(
    timeout_s=240.0,  # includes waiting for our own per-minute limits on a cache miss
    stream_first_token_timeout_s=240.0,
    request_deadline_s=900.0,
    max_embed_wait_s=240.0,
)


def make_fake_gateway(settings: Settings) -> EvalGateway:
    """Step 14: every task and the embeddings on the offline FakeProvider (LLM_MODE=fake).
    No keys, no cache, no network: what CI uses for the smoke eval."""
    fake = LLMGateway.fake(embedding_dim=settings.embedding_dim)
    return EvalGateway(providers=fake.providers, chains=fake.chains, embedding=fake.embedding,
                       embedding_dim=fake.embedding_dim, policy=EVAL_POLICY)


def make_gateway(
    settings: Settings,
    cache: DiskCache,
    ledger: UsageLedger,
    *,
    chains: dict[str, list[str]] | None = None,
    embedding_model: str | None = None,
    offline: bool = False,
) -> EvalGateway:
    """An eval gateway. `chains` overrides task chains with explicit model lists, e.g.
    {"answer": ["openai/gpt-oss-120b"], "json": ["gemini-3.5-flash-lite"]}; other tasks keep the
    app's chains from .env. Offline mode needs no API keys (everything must be cached).
    LLM_MODE=fake: the FakeProvider answers everything (`chains` and `embedding_model` are ignored)."""
    if settings.llm_mode == "fake":
        return make_fake_gateway(settings)
    gemini_key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else "offline"
    groq_key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else "offline"
    if not offline and not settings.gemini_api_key:
        raise SystemExit("GEMINI_API_KEY is missing in api/.env (embeddings need it). Use --offline for cache-only runs.")
    providers: dict[str, LLMProvider] = {
        GEMINI: CachingProvider(GeminiProvider(gemini_key), cache, ledger, offline=offline),
        GROQ: CachingProvider(
            OpenAICompatibleProvider(name=GROQ, api_key=groq_key, base_url=settings.groq_base_url,
                                     vision_models=frozenset()),
            cache, ledger, offline=offline,
        ),
    }
    base = build_chains({GEMINI: settings.gemini_model, GROQ: settings.groq_model if (settings.groq_api_key or offline) else []})
    final: dict[Task, list[ModelRef]] = {task: list(chain) for task, chain in base.items()}
    for task, models in (chains or {}).items():
        final[task] = [ModelRef(provider_of(m), m, get_spec(m)) for m in models]  # type: ignore[index]
    model = embedding_model or settings.gemini_embedding_model
    return EvalGateway(
        providers=providers,
        chains=final,
        embedding=ModelRef(GEMINI, model, get_spec(model)),
        embedding_dim=settings.embedding_dim,
        policy=EVAL_POLICY,
    )
