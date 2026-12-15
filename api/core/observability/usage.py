"""LLM usage: who each gateway call is for, and the batched writer to the llm_calls table.

Two pieces:

1. UsageContext (a ContextVar, like the request id): the ids we know for the current work:
   organization, team, user, conversation, message, document. The HTTP middleware starts an
   empty one per request, auth fills in the user, the answer service adds the conversation and
   message. Every gateway call copies these ids into its usage row and appends the row to
   `context.calls`, so the answer service can sum the TOTAL cost of its request.

2. UsageRecorder: rows go into an in-process asyncio.Queue (put_nowait: microseconds, never
   waits for the database). One background task writes them in batches: when 50 rows are
   waiting or 2 seconds after the first row, whichever comes first, and once more on shutdown.
   If the database write fails, the batch is logged and dropped: usage rows are for dashboards,
   and a user's answer must never fail because of them.

Privacy: a row holds ids, model names, token counts, timings and costs. Never prompt or answer text.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbPool, service_connection
from core.observability.prometheus import USAGE_ROWS_DROPPED

logger = logging.getLogger("core.llm.usage")

ID_FIELDS = ("org_id", "team_id", "user_id", "conversation_id", "message_id", "document_id")


@dataclass
class UsageRecord:
    """One llm_calls row: one attempt at one model."""

    task: str
    provider: str
    model: str
    status: str  # ok | error | timeout | rate_limited | stopped
    attempt: int = 1
    fallback_used: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0
    audio_seconds: float = 0.0  # speech-to-text only
    request_id: str | None = None
    org_id: UUID | None = None
    team_id: UUID | None = None
    user_id: UUID | None = None
    conversation_id: UUID | None = None
    message_id: UUID | None = None
    document_id: UUID | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class UsageContext:
    org_id: UUID | None = None
    team_id: UUID | None = None
    user_id: UUID | None = None
    conversation_id: UUID | None = None
    message_id: UUID | None = None
    document_id: UUID | None = None
    calls: list[UsageRecord] = field(default_factory=list)

    def ids(self) -> dict[str, UUID | None]:
        return {name: getattr(self, name) for name in ID_FIELDS}


_usage: ContextVar[UsageContext | None] = ContextVar("llm_usage", default=None)


def current_usage() -> UsageContext | None:
    return _usage.get()


def start_usage(context: UsageContext | None = None) -> Token[UsageContext | None]:
    """The middleware calls this once per request (a fresh, empty context)."""
    return _usage.set(context or UsageContext())


def reset_usage(token: Token[UsageContext | None]) -> None:
    try:
        _usage.reset(token)
    except ValueError:  # reset from another context (e.g. a stream closed by another task)
        pass


def bind_usage(**ids: UUID | None) -> None:
    """Fill in ids of the CURRENT context (e.g. the verified user). No context = no-op.

    It mutates the shared object instead of setting the ContextVar, so it also works from a
    thread-pool dependency (FastAPI runs sync dependencies in a copy of the context)."""
    context = _usage.get()
    if context is None:
        return
    for name, value in ids.items():
        if name not in ID_FIELDS:
            raise ValueError(f"unknown usage id: {name}")
        setattr(context, name, value)


@contextmanager
def usage_scope(**ids: UUID | None) -> Iterator[UsageContext]:
    """A child context for one unit of work (one chat answer, one document job): it inherits
    the parent's ids, overrides the given ones and collects ITS OWN calls (for per-answer totals)."""
    parent = _usage.get()
    inherited = parent.ids() if parent else {}
    context = UsageContext(**{**inherited, **{k: v for k, v in ids.items() if v is not None}})
    token = _usage.set(context)
    try:
        yield context
    finally:
        reset_usage(token)


# --- per-request totals ---------------------------------------------------------------------


@dataclass
class TaskUsage:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


@dataclass
class UsageSummary:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    by_task: dict[str, TaskUsage] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["cost_usd"] = round(self.cost_usd, 8)
        for task in data["by_task"].values():
            task["cost_usd"] = round(task["cost_usd"], 8)
        return data


def summarize_usage(calls: Sequence[UsageRecord]) -> UsageSummary:
    """Total + per-task breakdown of a request's calls (the same numbers as
    `sum(...) from llm_calls where request_id = ... group by task`). Failed attempts count as
    calls with zero tokens; a stopped stream counts its estimated tokens."""
    summary = UsageSummary()
    for call in calls:
        task = summary.by_task.setdefault(call.task, TaskUsage())
        for target in (summary, task):
            target.calls += 1
            target.tokens_in += call.tokens_in
            target.tokens_out += call.tokens_out
            target.cost_usd += call.estimated_cost_usd
    return summary


# --- the batched writer ---------------------------------------------------------------------


class UsageSink(Protocol):
    def record(self, row: UsageRecord) -> None: ...

    async def aclose(self) -> None: ...


class NullUsageSink:
    """Default (tests, scripts without a database): rows only live in UsageContext.calls."""

    def record(self, row: UsageRecord) -> None:
        pass

    async def aclose(self) -> None:
        pass


type UsageWriter = Callable[[Sequence[UsageRecord]], Awaitable[None]]


class UsageRecorder:
    def __init__(
        self,
        writer: UsageWriter,
        *,
        batch_size: int = 50,
        flush_interval_s: float = 2.0,
        max_queue: int = 10_000,
        close_timeout_s: float = 5.0,
    ) -> None:
        self._writer = writer
        self.batch_size = batch_size
        self.flush_interval_s = flush_interval_s
        self.close_timeout_s = close_timeout_s
        self._queue: asyncio.Queue[UsageRecord | None] = asyncio.Queue(maxsize=max_queue)
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self.written = 0
        self.dropped = 0

    def record(self, row: UsageRecord) -> None:
        """Never blocks and never raises: a full queue or a closed recorder drops the row."""
        if self._closed:
            self._drop(1, "recorder closed")
            return
        try:
            self._queue.put_nowait(row)
        except asyncio.QueueFull:
            self._drop(1, "queue full")
            return
        if self._task is None:
            # Started lazily: the first row comes from inside the running event loop.
            self._task = asyncio.get_running_loop().create_task(self._run(), name="llm-usage-writer")

    async def aclose(self) -> None:
        """Flush everything still queued (app shutdown / end of a script)."""
        if self._closed:
            return
        self._closed = True
        if self._task is None:
            return
        await self._queue.put(None)  # tells the loop: write what you have, then stop
        try:
            await asyncio.wait_for(self._task, timeout=self.close_timeout_s)
        except TimeoutError:
            logger.error("llm_usage_close_timeout rows_left=%d", self._queue.qsize())

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            first = await self._queue.get()
            if first is None:
                return
            batch = [first]
            deadline = loop.time() + self.flush_interval_s
            stop = False
            while len(batch) < self.batch_size:
                timeout = deadline - loop.time()
                if timeout <= 0:
                    break
                try:
                    row = await asyncio.wait_for(self._queue.get(), timeout)
                except TimeoutError:
                    break
                if row is None:
                    stop = True
                    break
                batch.append(row)
            await self._write(batch)
            if stop:
                # Anything queued after the stop signal is still written.
                rest: list[UsageRecord] = []
                while not self._queue.empty():
                    item = self._queue.get_nowait()
                    if item is not None:
                        rest.append(item)
                for i in range(0, len(rest), self.batch_size):
                    await self._write(rest[i : i + self.batch_size])
                return

    async def _write(self, batch: list[UsageRecord]) -> None:
        try:
            await self._writer(batch)
            self.written += len(batch)
        except Exception:  # noqa: BLE001  (usage rows must never break anything)
            logger.exception("llm_usage_write_failed rows=%d (dropped)", len(batch))
            self._drop(len(batch), "write failed", log=False)

    def _drop(self, n: int, reason: str, *, log: bool = True) -> None:
        self.dropped += n
        USAGE_ROWS_DROPPED.inc(n)
        if log:
            logger.warning("llm_usage_dropped rows=%d reason=%s", n, reason)


INSERT_LLM_CALL = """
insert into public.llm_calls (
  created_at, request_id, org_id, team_id, user_id, task, provider, model, status, fallback_used, attempt,
  tokens_in, tokens_out, latency_ms, estimated_cost_usd, audio_seconds, conversation_id, message_id, document_id,
  metadata
) values (
  %(created_at)s, %(request_id)s,
  (select o.id from public.organizations o
    where o.id = coalesce(%(org_id)s::uuid, (select p.org_id from public.profiles p where p.id = %(user_id)s::uuid))),
  (select t.id from public.teams t where t.id = %(team_id)s::uuid),
  (select p.id from public.profiles p where p.id = %(user_id)s::uuid),
  %(task)s, %(provider)s, %(model)s, %(status)s, %(fallback_used)s, %(attempt)s,
  %(tokens_in)s, %(tokens_out)s, %(latency_ms)s, %(estimated_cost_usd)s, %(audio_seconds)s,
  (select c.id from public.conversations c where c.id = %(conversation_id)s::uuid),
  %(message_id)s,
  (select d.id from public.documents d where d.id = %(document_id)s::uuid),
  %(metadata)s
)
"""


def _row_params(row: UsageRecord) -> dict[str, Any]:
    params = asdict(row)
    params["request_id"] = (row.request_id or "")[:64] or None
    params["metadata"] = Jsonb(row.metadata)
    return params


class PgUsageWriter:
    """Writes a batch with the backend's own role (users can't write llm_calls). Ids are looked
    up with sub-selects: an id deleted in the meantime becomes null instead of failing the batch;
    a missing org_id is taken from the user's profile."""

    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def __call__(self, rows: Sequence[UsageRecord]) -> None:
        async with service_connection(self.pool) as conn, conn.cursor() as cur:
            await cur.executemany(INSERT_LLM_CALL, [_row_params(r) for r in rows])
