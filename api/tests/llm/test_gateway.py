"""Offline unit tests for the LLM gateway (fake providers, fake clock, no network)."""

import time

import pytest
from pydantic import BaseModel

from app.config import Settings
from core.llm.catalog import ModelSpec
from core.llm.chains import build_chains, validate_chains
from core.llm.errors import (
    AllModelsFailedError,
    AllProvidersBusyError,
    AuthError,
    EmbeddingError,
    JSONOutputError,
    LLMConfigError,
    RateLimitedError,
    TransientError,
)
from core.llm.gateway import GatewayPolicy
from core.llm.limits import RateLimiter, TokenBudget
from core.llm.pricing import estimate_cost_usd
from core.llm.providers.gemini import l2_normalize
from core.llm.types import ChatMessage, ImageInput
from core.observability.tracing import NoopTracer, create_tracer
from tests.llm.fakes import HANG, FakeClock, FakeProvider, make_gateway, ref

pytestmark = pytest.mark.anyio

HELLO = [ChatMessage(role="user", content="hello")]


def transient(model: str = "m") -> TransientError:
    return TransientError("boom", provider="a", model=model, status_code=503)


# --- config / chains ----------------------------------------------------------


def test_comma_list_parsing() -> None:
    settings = Settings(_env_file=None, gemini_model=" a, b ,c,", groq_model="x")  # type: ignore[call-arg]
    assert settings.gemini_model == ["a", "b", "c"]
    assert settings.groq_model == ["x"]
    assert Settings(_env_file=None).openrouter_model == []  # type: ignore[call-arg]


def test_comma_list_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b, qwen/qwen3.8-27b")
    assert Settings(_env_file=None).groq_model == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]  # type: ignore[call-arg]


def test_build_chains_order() -> None:
    chains = build_chains({"gemini": ["g1", "g2-lite", "g3-lite"], "groq": ["q1", "q2"], "openrouter": ["o1"]})
    keys = {task: [r.key for r in chain] for task, chain in chains.items()}
    assert keys["answer"] == ["gemini:g1", "groq:q1", "gemini:g2-lite", "gemini:g3-lite", "groq:q2", "openrouter:o1"]
    assert keys["fast"] == ["groq:q2", "gemini:g2-lite", "gemini:g3-lite", "groq:q1", "openrouter:o1"]
    assert keys["json"] == ["gemini:g1", "groq:q1", "gemini:g2-lite", "gemini:g3-lite"]
    assert keys["vision"] == ["gemini:g1", "gemini:g2-lite", "gemini:g3-lite"]
    assert keys["rerank"] == ["gemini:g2-lite", "gemini:g3-lite", "groq:q1", "groq:q2", "gemini:g1"]


def test_speakers_use_the_strongest_listening_model_first() -> None:
    """In the comparison it had 15/15 lines right, the lite models 10 and 8. Minutes stay on the lite models."""
    flash, lite, lite_old = "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
    chains = build_chains({"gemini": [flash, lite, lite_old], "groq": ["openai/gpt-oss-120b"]})
    assert [r.model for r in chains["diarize"]] == [flash, lite, lite_old, "openai/gpt-oss-120b"]
    assert [r.model for r in chains["minutes"]] == [lite, lite_old, "openai/gpt-oss-120b", flash]


def test_lease_pages_are_read_by_lite_models_first_and_only_by_models_that_see() -> None:
    flash, lite, lite_old = "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
    chains = build_chains({"gemini": [flash, lite, lite_old], "groq": ["openai/gpt-oss-120b"]})
    assert [r.model for r in chains["vision_extract"]] == [lite, lite_old, flash]
    assert [r.model for r in chains["lease"]] == [lite, lite_old, "openai/gpt-oss-120b", flash]
    assert [r.model for r in chains["career"]] == [lite, lite_old, "openai/gpt-oss-120b", flash]


def test_build_chains_without_disabled_provider() -> None:
    chains = build_chains({"gemini": ["g1"], "groq": ["q1"]})  # openrouter disabled
    assert [r.key for r in chains["answer"]] == ["gemini:g1", "groq:q1"]
    assert [r.key for r in chains["fast"]] == ["groq:q1"]  # single groq model is not duplicated


def test_validate_chains_errors() -> None:
    with pytest.raises(LLMConfigError, match="'vision' is empty"):
        validate_chains(build_chains({"groq": ["q1"]}), ["groq"])
    with pytest.raises(LLMConfigError, match="unknown provider 'gemini'"):
        validate_chains(build_chains({"gemini": ["g1"]}), ["groq"])


# --- retry / fallback -----------------------------------------------------------


async def test_retry_then_success() -> None:
    a = FakeProvider("a", {"m1": [transient(), "second time"]})
    gateway, clock = make_gateway({"a": a}, [ref("a", "m1")])
    response = await gateway.generate(HELLO)
    assert response.text == "second time"
    assert a.calls == ["m1", "m1"]
    assert clock.sleeps == [1.0]  # one short backoff (jitter off in tests)
    assert response.fallback_used is False


async def test_short_retry_after_is_respected() -> None:
    limited = RateLimitedError("slow down", provider="a", model="m1", status_code=429, retry_after_s=1.5)
    a = FakeProvider("a", {"m1": [limited, "ok"]})
    gateway, clock = make_gateway({"a": a}, [ref("a", "m1")])
    await gateway.generate(HELLO)
    assert clock.sleeps == [1.5]


async def test_long_retry_after_falls_back_without_waiting() -> None:
    busy = TransientError("overloaded", provider="a", model="m1", status_code=503, retry_after_s=30)
    a, b = FakeProvider("a", {"m1": [busy]}), FakeProvider("b")
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])
    assert (await gateway.generate(HELLO)).provider == "b"
    assert a.calls == ["m1"]
    assert clock.sleeps == []


async def test_fallback_after_max_retries() -> None:
    a = FakeProvider("a", {"m1": [transient()]})
    b = FakeProvider("b", {"m2": ["from b"]})
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])
    response = await gateway.generate(HELLO)
    assert a.calls == ["m1"] * 2  # 1 try + 1 short retry
    assert clock.sleeps == [1.0]  # the only wait
    assert (response.provider, response.text, response.fallback_used) == ("b", "from b", True)


async def test_no_retry_on_401() -> None:
    a = FakeProvider("a", {"m1": [AuthError("bad key", provider="a", model="m1", status_code=401)]})
    b = FakeProvider("b")
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])
    response = await gateway.generate(HELLO)
    assert a.calls == ["m1"]  # exactly one try
    assert clock.sleeps == []
    assert response.provider == "b"


async def test_all_failed_error_is_clear() -> None:
    a = FakeProvider("a", {"m1": [AuthError("bad key", provider="a", model="m1", status_code=401)]})
    gateway, _ = make_gateway({"a": a}, [ref("a", "m1")])
    with pytest.raises(AllModelsFailedError, match="a:m1 failed: AuthError"):
        await gateway.generate(HELLO)


# --- timeouts / deadline ---------------------------------------------------------


async def test_timeout_falls_back_immediately_without_retry() -> None:
    a = FakeProvider("a", {"m1": [HANG]})
    b = FakeProvider("b", {"m2": ["from b"]})
    policy = GatewayPolicy(timeout_s=0.05, backoff_jitter_s=0)
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")], policy=policy)
    response = await gateway.generate(HELLO)
    assert (response.provider, response.fallback_used) == ("b", True)
    assert a.calls == ["m1"]  # the slow model got exactly ONE try
    assert clock.sleeps == []  # no backoff wait before falling back


async def test_stream_first_token_timeout_falls_back() -> None:
    a = FakeProvider("a", {"m1": [HANG]})
    b = FakeProvider("b", {"m2": ["fast answer"]})
    policy = GatewayPolicy(stream_first_token_timeout_s=0.05, backoff_jitter_s=0)
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")], policy=policy)
    chunks = [c async for c in gateway.stream(HELLO)]
    assert "".join(c.text for c in chunks) == "fast answer "
    assert chunks[-1].provider == "b" and chunks[-1].fallback_used
    assert a.calls == ["m1"]


async def test_total_deadline_is_respected() -> None:
    models = [f"m{i}" for i in range(5)]
    a = FakeProvider("a", {m: [HANG] for m in models})
    policy = GatewayPolicy(timeout_s=0.1, request_deadline_s=0.25, backoff_jitter_s=0)
    gateway, _ = make_gateway({"a": a}, [ref("a", m) for m in models], policy=policy, real_time=True)

    started = time.monotonic()
    with pytest.raises(AllProvidersBusyError, match="All providers are busy"):
        await gateway.generate(HELLO)
    elapsed = time.monotonic() - started

    assert elapsed < 0.4  # stopped at the 0.25s deadline, not after 5 x 0.1s
    assert a.calls == ["m0", "m1", "m2"]  # 0.1 + 0.1 + the last 0.05; m3, m4 never tried


async def test_no_retry_when_deadline_too_close() -> None:
    a = FakeProvider("a", {"m1": [transient()]})
    policy = GatewayPolicy(request_deadline_s=2.5, backoff_jitter_s=0)  # less than wait (2s) + 1s
    gateway, clock = make_gateway({"a": a}, [ref("a", "m1")], policy=policy)
    with pytest.raises(AllModelsFailedError):
        await gateway.generate(HELLO)
    assert a.calls == ["m1"]
    assert clock.sleeps == []


# --- health / capabilities / limits ----------------------------------------------


async def test_cooldown_skip_after_429() -> None:
    limited = RateLimitedError("quota", provider="a", model="m1", status_code=429, retry_after_s=60)
    a = FakeProvider("a", {"m1": [limited, "ok"]})
    b = FakeProvider("b")
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])

    # Retry-After (60s) is longer than max_retry_wait_s, so no retry: cooldown + fallback.
    assert (await gateway.generate(HELLO)).provider == "b"
    assert (await gateway.generate(HELLO)).provider == "b"
    assert a.calls == ["m1"]  # skipped during cooldown
    clock.now += 61
    assert (await gateway.generate(HELLO)).provider == "a"  # cooldown over


async def test_circuit_breaker_opens_after_repeated_5xx() -> None:
    a = FakeProvider("a", {"m1": [transient()]})
    b = FakeProvider("b")
    policy = GatewayPolicy(max_attempts=1, circuit_failures=2, circuit_open_s=30, backoff_jitter_s=0)
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")], policy=policy)
    await gateway.generate(HELLO)
    await gateway.generate(HELLO)  # 2nd consecutive failure opens the circuit
    await gateway.generate(HELLO)
    assert a.calls == ["m1", "m1"]
    assert gateway.status()["models"][0]["health"] == "circuit_open"
    clock.now += 31
    await gateway.generate(HELLO)
    assert a.calls == ["m1", "m1", "m1"]


async def test_capability_skip_vision_and_context() -> None:
    small = ModelSpec(max_context_tokens=10)
    vision = ModelSpec(max_context_tokens=100_000, supports_vision=True)
    a, b = FakeProvider("a"), FakeProvider("b")
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "small", small), ref("b", "big", vision)])

    long_prompt = [ChatMessage(role="user", content="가" * 100)]
    assert (await gateway.generate(long_prompt)).model == "big"

    image = [ChatMessage(role="user", content="hi", images=[ImageInput(data=b"x")])]
    assert (await gateway.generate(image)).model == "big"
    assert a.calls == []


async def test_capability_skip_json() -> None:
    no_json = ModelSpec(max_context_tokens=1000, supports_json=False)
    a, b = FakeProvider("a"), FakeProvider("b", {"m2": ['{"name": "Kim"}']})

    class Name(BaseModel):
        name: str

    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1", no_json), ref("b", "m2")])
    result = await gateway.generate_json(HELLO, Name)
    assert result.data.name == "Kim"
    assert a.calls == []


async def test_daily_cap_skip() -> None:
    capped = ModelSpec(max_context_tokens=1000, requests_per_day=10)
    a, b = FakeProvider("a"), FakeProvider("b")
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1", capped), ref("b", "m2")])
    for _ in range(12):
        await gateway.generate(HELLO)
    # 95% of 10 = 9 -> we stop BEFORE the provider's real cap.
    assert len(a.calls) == 9
    assert len(b.calls) == 3


async def test_rate_limiter_spacing() -> None:
    clock = FakeClock()
    limiter = RateLimiter(rpm=10, clock=clock)  # one request every 6s
    waits = [limiter.reserve(max_wait_s=60) for _ in range(3)]
    assert waits == [0.0, 6.0, 12.0]
    assert limiter.reserve(max_wait_s=10) is None  # would wait 18s: refuse, try another model
    clock.now += 60
    assert limiter.reserve(max_wait_s=10) == 0.0


async def test_token_budget_sliding_window() -> None:
    clock = FakeClock()
    budget = TokenBudget(tpm=30_000, clock=clock)
    assert budget.reserve(25_000, max_wait_s=120) == 0.0
    clock.now += 20
    # 25K + 10K > 30K: wait until the first 25K is a minute old (40s from now).
    assert budget.reserve(10_000, max_wait_s=120) == 40.0
    assert budget.reserve(40_000, max_wait_s=120) is None  # bigger than a whole minute's budget
    assert budget.reserve(30_000, max_wait_s=10) is None  # would wait too long: refuse, book nothing
    clock.now += 41  # 61s after the first booking: it has left the window
    assert budget.used() == 10_000


async def test_embed_batch_waits_for_tpm_budget() -> None:
    embed_spec = ModelSpec(max_context_tokens=10_000, supports_embeddings=True, tokens_per_minute=1000)
    a = FakeProvider("a")
    gateway, clock = make_gateway({"a": a}, [ref("a", "m1")], embedding=ref("a", "emb", embed_spec))
    texts = ["가" * 600] * 3  # ~600 tokens each (estimate: 1 token per Hangul syllable)

    result = await gateway.embed(texts)

    assert len(result.vectors) == 3
    assert a.calls == ["emb:document:1"] * 3  # 2 texts (1200 tokens) would not fit in 1000 TPM
    assert clock.sleeps == [60.0, 60.0]  # each later batch waits for the next minute's budget


async def test_chat_falls_back_when_tpm_budget_full() -> None:
    small_tpm = ModelSpec(max_context_tokens=100_000, tokens_per_minute=500)
    a, b = FakeProvider("a"), FakeProvider("b")
    gateway, clock = make_gateway({"a": a, "b": b}, [ref("a", "m1", small_tpm), ref("b", "m2")])
    prompt = [ChatMessage(role="user", content="가" * 400)]  # ~400 tokens
    assert (await gateway.generate(prompt)).provider == "a"
    # The 2nd call would need a ~60s wait for model a: chat does not wait that long, it falls back.
    assert (await gateway.generate(prompt)).provider == "b"
    assert clock.sleeps == []


async def test_prompt_bigger_than_tpm_is_skipped() -> None:
    small_tpm = ModelSpec(max_context_tokens=100_000, tokens_per_minute=100)
    a, b = FakeProvider("a"), FakeProvider("b")
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1", small_tpm), ref("b", "m2")])
    assert (await gateway.generate([ChatMessage(role="user", content="가" * 1000)])).provider == "b"
    assert a.calls == []


async def test_gateway_waits_for_rate_limiter() -> None:
    limited = ModelSpec(max_context_tokens=1000, rpm=30)  # every 2s
    a = FakeProvider("a")
    gateway, clock = make_gateway({"a": a}, [ref("a", "m1", limited)])
    await gateway.generate(HELLO)
    await gateway.generate(HELLO)
    assert clock.sleeps == [2.0]


# --- JSON ------------------------------------------------------------------------


class Person(BaseModel):
    name: str
    company: str
    role: str


async def test_json_repair_retry() -> None:
    a = FakeProvider("a", {"m1": ['{"name": "김민지"}', '```json\n{"name": "김민지", "company": "카카오", "role": "개발자"}\n```']})
    gateway, _ = make_gateway({"a": a}, [ref("a", "m1")])
    result = await gateway.generate_json(HELLO, Person)
    assert result.data == Person(name="김민지", company="카카오", role="개발자")
    assert len(a.calls) == 2


async def test_json_gives_up_after_one_repair() -> None:
    a = FakeProvider("a", {"m1": ["not json"]})
    gateway, _ = make_gateway({"a": a}, [ref("a", "m1")])
    with pytest.raises(JSONOutputError):
        await gateway.generate_json(HELLO, Person)
    assert len(a.calls) == 2


# --- stream / embed / cost / tracing ------------------------------------------------


async def test_stream_falls_back_before_first_chunk() -> None:
    a = FakeProvider("a", {"m1": [AuthError("bad key", provider="a", model="m1", status_code=401)]})
    b = FakeProvider("b", {"m2": ["안녕 하세요"]})
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])
    chunks = [c async for c in gateway.stream(HELLO)]
    assert "".join(c.text for c in chunks) == "안녕 하세요 "
    final = chunks[-1]
    assert final.done and final.tokens_in == 10 and final.tokens_out == 2 and final.fallback_used


async def test_embed_batches_and_dim() -> None:
    a = FakeProvider("a")
    policy = GatewayPolicy(embed_batch_size=2)
    gateway, _ = make_gateway({"a": a}, [ref("a", "m1")], embedding=ref("a", "emb"), dim=8, policy=policy)
    result = await gateway.embed(["a", "b", "c"], task="query")
    assert a.calls == ["emb:query:2", "emb:query:1"]
    assert result.model == "emb" and result.dim == 8
    assert all(len(v) == 8 for v in result.vectors)


async def test_embed_has_no_fallback() -> None:
    a = FakeProvider("a")
    gateway, _ = make_gateway({"a": a}, [ref("a", "m1")], embedding=ref("a", "no-embed"))
    with pytest.raises(EmbeddingError, match="no-embed"):
        await gateway.embed(["x"])


def test_l2_normalize() -> None:
    assert l2_normalize([3.0, 4.0]) == [0.6, 0.8]
    assert l2_normalize([0.0, 0.0]) == [0.0, 0.0]


def test_cost_calculation() -> None:
    # gpt-oss-120b: $0.33 in / $0.71 out per 1M tokens
    assert estimate_cost_usd("openai/gpt-oss-120b", 1_000_000, 1_000_000) == pytest.approx(1.04)
    assert estimate_cost_usd("gemini-3.1-flash-lite", 2000, 1000) == pytest.approx(0.002)
    assert estimate_cost_usd("some/model:free", 10_000, 10_000) == 0.0
    assert estimate_cost_usd("unknown-model", 10_000, 10_000) == 0.0


async def test_response_includes_cost() -> None:
    a = FakeProvider("a")
    gateway, _ = make_gateway({"a": a}, [ref("a", "gemini-3.1-flash-lite")])
    response = await gateway.generate(HELLO)
    assert response.estimated_cost_usd == estimate_cost_usd("gemini-3.1-flash-lite", 10, 5)


def test_tracing_noop_without_keys() -> None:
    settings = Settings(_env_file=None, langfuse_public_key="", langfuse_secret_key="")  # type: ignore[call-arg]
    tracer = create_tracer(settings)
    assert isinstance(tracer, NoopTracer)
    assert tracer.enabled is False
