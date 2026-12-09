"""Step 13 offline: the batched usage writer, per-request cost totals, per-attempt rows from the
gateway, stopped streams, the in-memory quota store and /metrics access."""

import asyncio
from collections.abc import Sequence
from contextlib import aclosing
from datetime import date

import pytest
from pydantic import SecretStr

from app.config import Settings
from core.llm.errors import RateLimitedError
from core.llm.quota import InMemoryQuota, quota_day
from core.observability.prometheus import metrics_allowed
from core.observability.usage import (
    UsageContext,
    UsageRecord,
    UsageRecorder,
    bind_usage,
    reset_usage,
    start_usage,
    summarize_usage,
    usage_scope,
)
from core.llm.types import ChatMessage
from tests.llm.fakes import SPEC, FakeProvider, make_gateway, ref

pytestmark = pytest.mark.anyio
MESSAGES = [ChatMessage(role="user", content="안녕하세요")]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def row(task: str = "answer", **kw: object) -> UsageRecord:
    return UsageRecord(task=task, provider="p", model="m", status="ok", **kw)  # type: ignore[arg-type]


class Sink:
    """A writer that remembers each batch (or fails on purpose)."""

    def __init__(self, fail: bool = False) -> None:
        self.batches: list[list[UsageRecord]] = []
        self.fail = fail

    async def __call__(self, rows: Sequence[UsageRecord]) -> None:
        if self.fail:
            raise RuntimeError("database is down")
        self.batches.append(list(rows))


# --- the batching queue -----------------------------------------------------------------------


async def test_flushes_when_the_batch_is_full() -> None:
    sink = Sink()
    recorder = UsageRecorder(sink, batch_size=3, flush_interval_s=60)
    for _ in range(7):
        recorder.record(row())
    await asyncio.sleep(0.05)  # no 60 s wait: two full batches go out right away
    assert [len(b) for b in sink.batches] == [3, 3]
    await recorder.aclose()  # the 7th row is written on shutdown
    assert [len(b) for b in sink.batches] == [3, 3, 1]
    assert recorder.written == 7 and recorder.dropped == 0


async def test_flushes_after_the_interval_even_if_the_batch_is_small() -> None:
    sink = Sink()
    recorder = UsageRecorder(sink, batch_size=50, flush_interval_s=0.05)
    recorder.record(row())
    recorder.record(row())
    await asyncio.sleep(0.02)
    assert sink.batches == []  # still collecting
    await asyncio.sleep(0.1)
    assert [len(b) for b in sink.batches] == [2]
    await recorder.aclose()


async def test_shutdown_flushes_everything_and_later_rows_are_dropped() -> None:
    sink = Sink()
    recorder = UsageRecorder(sink, batch_size=50, flush_interval_s=60)
    for _ in range(5):
        recorder.record(row())
    await recorder.aclose()
    assert sum(len(b) for b in sink.batches) == 5
    recorder.record(row())  # after close: dropped, never raises
    assert recorder.dropped == 1


async def test_a_failing_database_drops_the_batch_and_never_raises() -> None:
    recorder = UsageRecorder(Sink(fail=True), batch_size=2, flush_interval_s=60)
    for _ in range(4):
        recorder.record(row())
    await recorder.aclose()
    assert recorder.dropped == 4 and recorder.written == 0


async def test_a_full_queue_drops_rows_instead_of_blocking() -> None:
    recorder = UsageRecorder(Sink(), batch_size=50, flush_interval_s=60, max_queue=2)
    for _ in range(5):
        recorder.record(row())  # returns immediately every time
    assert recorder.dropped >= 2
    await recorder.aclose()


async def test_gateway_call_succeeds_when_usage_writes_fail() -> None:
    provider = FakeProvider("a", {"m1": ["the answer"]})
    gateway, _ = make_gateway({"a": provider}, [ref("a", "m1")])
    gateway.usage_sink = UsageRecorder(Sink(fail=True), batch_size=1, flush_interval_s=0.01)
    response = await gateway.generate(MESSAGES)
    assert response.text == "the answer"
    await gateway.aclose()
    assert gateway.usage_sink.dropped == 1  # type: ignore[attr-defined]


# --- cost aggregation per request ---------------------------------------------------------------


def test_summarize_usage_totals_and_breakdown() -> None:
    calls = [
        row("fast", tokens_in=300, tokens_out=40, estimated_cost_usd=0.0004),
        row("embed", tokens_in=12, estimated_cost_usd=0.000002),
        row("rerank", tokens_in=2000, tokens_out=100, estimated_cost_usd=0.001),
        row("answer", estimated_cost_usd=0.0),  # a failed attempt: counted, no tokens
        row("answer", tokens_in=1800, tokens_out=400, estimated_cost_usd=0.002),
    ]
    summary = summarize_usage(calls)
    assert (summary.calls, summary.tokens_in, summary.tokens_out) == (5, 4112, 540)
    assert summary.cost_usd == pytest.approx(0.003402)
    assert summary.by_task["answer"].calls == 2
    assert summary.by_task["answer"].tokens_in == 1800
    data = summary.as_dict()
    assert set(data["by_task"]) == {"fast", "embed", "rerank", "answer"}
    assert summarize_usage([]).as_dict()["cost_usd"] == 0


async def test_usage_scope_inherits_ids_and_collects_its_own_calls() -> None:
    token = start_usage(UsageContext())
    try:
        user = __import__("uuid").uuid4()
        bind_usage(user_id=user)
        provider = FakeProvider("a", {"m1": ["x"]})
        gateway, _ = make_gateway({"a": provider}, [ref("a", "m1")])
        await gateway.generate(MESSAGES)  # belongs to the request, not to the scope below
        conversation = __import__("uuid").uuid4()
        with usage_scope(conversation_id=conversation) as scope:
            await gateway.generate(MESSAGES, task="fast")
        assert len(scope.calls) == 1
        assert scope.calls[0].user_id == user and scope.calls[0].conversation_id == conversation
    finally:
        reset_usage(token)


# --- per-attempt rows from the gateway ---------------------------------------------------------


async def test_gateway_records_failed_attempt_then_fallback() -> None:
    limited = RateLimitedError("quota", provider="a", model="m1", status_code=429, retry_after_s=60)
    a = FakeProvider("a", {"m1": [limited]})
    b = FakeProvider("b", {"m2": ["fine"]})
    gateway, _ = make_gateway({"a": a, "b": b}, [ref("a", "m1"), ref("b", "m2")])
    with usage_scope() as scope:
        await gateway.generate(MESSAGES)
    rows = [(r.provider, r.status, r.attempt, r.fallback_used, r.tokens_in) for r in scope.calls]
    assert rows == [("a", "rate_limited", 1, False, 0), ("b", "ok", 2, True, 10)]
    assert scope.calls[0].metadata == {"error": "RateLimitedError"}


async def test_stopped_stream_records_a_stopped_row_with_estimated_tokens() -> None:
    provider = FakeProvider("a", {"m1": ["one two three four five six"]})
    gateway, _ = make_gateway({"a": provider}, [ref("a", "m1")])
    with usage_scope() as scope:
        async with aclosing(gateway.stream(MESSAGES)) as stream:
            async for _chunk in stream:
                break  # the user pressed Stop after the first piece
    assert [r.status for r in scope.calls] == ["stopped"]
    stopped = scope.calls[0]
    assert stopped.tokens_in > 0 and stopped.tokens_out > 0
    assert stopped.metadata == {"tokens_estimated": True}


async def test_embedding_rows_use_the_embed_task() -> None:
    provider = FakeProvider("a")
    gateway, _ = make_gateway({"a": provider}, [ref("a", "m1")], embedding=ref("a", "emb"))
    with usage_scope() as scope:
        await gateway.embed(["가", "나"], task="query")
    assert [(r.task, r.model, r.status) for r in scope.calls] == [("embed", "emb", "ok")]


# --- quota store -----------------------------------------------------------------------------


async def test_daily_cap_reads_the_quota_store() -> None:
    capped = ref("a", "m1", SPEC.__class__(max_context_tokens=1000, requests_per_day=10))
    a = FakeProvider("a", {"m1": ["from m1"]})
    b = FakeProvider("b", {"m2": ["from m2"]})
    gateway, _ = make_gateway({"a": a, "b": b}, [capped, ref("b", "m2")])
    quota = InMemoryQuota()
    quota.add("a", "m1", date(2026, 12, 6), requests=9)  # e.g. used by another process today
    gateway.quota = quota
    response = await gateway.generate(MESSAGES)
    assert response.model == "m2"  # 9 >= floor(10 * 0.95): m1 is skipped


def test_quota_day_uses_each_providers_reset_timezone() -> None:
    from datetime import UTC, datetime

    moment = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # 19:00 on Dec 8 in California
    assert quota_day("gemini", moment) == date(2026, 12, 8)
    assert quota_day("groq", moment) == date(2026, 12, 9)


# --- /metrics access ---------------------------------------------------------------------------


def test_metrics_access_rules() -> None:
    assert metrics_allowed(Settings(environment="local"), None)
    staging = Settings(environment="staging", metrics_token=SecretStr("s3cret-token"))
    assert metrics_allowed(staging, "s3cret-token")
    assert not metrics_allowed(staging, "wrong")
    assert not metrics_allowed(staging, None)
    assert not metrics_allowed(Settings(environment="staging"), "anything")  # no token configured = closed
