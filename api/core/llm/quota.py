"""Daily quota counters per provider+model (requests and tokens per day).

Free tiers have DAILY limits (gemini-3.8-flash: 20 requests/day). The gateway stops using a model
at 95% of its limit. Before Step 13 the counters lived in memory: a restart reset them to 0 and
the eval runner didn't know what the API had used. Now they live in PostgreSQL:

    llm_quota_usage(provider, model, day, requests, tokens, audio_seconds)    day = the provider's reset day

Reading the DB on every request would add a round trip to every LLM call, so PgQuota keeps a
SHORT in-memory cache (default 3 s):
    usage()   = totals from the last DB sync + what THIS process added since (no I/O)
    add()     = add to the local "pending" deltas (no I/O)
    refresh() = if the cache is older than 3 s: send the pending deltas with llm_quota_add() and get
                the new totals back (one atomic INSERT ... ON CONFLICT DO UPDATE per model)
A background loop also syncs every few seconds, and close() sends the last deltas.

Trade-off: two processes can each see slightly old totals for up to ~3 s, so together they could
pass the cap by a few requests. The gateway's 95% safety margin covers that.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from core.db import DbPool, service_connection
from core.llm.limits import DailyUsage

logger = logging.getLogger("core.llm.quota")

# When each provider's daily quota resets. Gemini: midnight Pacific time. Groq / OpenRouter: UTC.
RESET_TIMEZONES: dict[str, ZoneInfo] = {"gemini": ZoneInfo("America/Los_Angeles")}
DEFAULT_RESET_TZ = ZoneInfo("UTC")

type QuotaKey = tuple[str, str, date]  # (provider, model, day)


def seconds_until_reset(provider: str, now: datetime | None = None) -> float:
    """How long until this provider's daily counters start again."""
    zone = RESET_TIMEZONES.get(provider, DEFAULT_RESET_TZ)
    local = (now or datetime.now(UTC)).astimezone(zone)
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), zone)
    return (midnight.astimezone(UTC) - local.astimezone(UTC)).total_seconds()


def quota_day(provider: str, now: datetime | None = None) -> date:
    """Today's date in the provider's reset timezone."""
    now = now or datetime.now(UTC)
    return now.astimezone(RESET_TIMEZONES.get(provider, DEFAULT_RESET_TZ)).date()


class QuotaStore(Protocol):
    def usage(self, provider: str, model: str, day: date) -> DailyUsage: ...

    def add(self, provider: str, model: str, day: date, *, requests: int = 0, tokens: int = 0,
            audio_seconds: float = 0.0) -> None: ...

    async def refresh(self, provider: str, model: str, day: date) -> None: ...

    async def aclose(self) -> None: ...


class InMemoryQuota:
    """One process only (tests, offline tools). Lost on restart."""

    def __init__(self) -> None:
        self._usage: dict[QuotaKey, DailyUsage] = {}

    def usage(self, provider: str, model: str, day: date) -> DailyUsage:
        return self._usage.setdefault((provider, model, day), DailyUsage(day=day))

    def add(self, provider: str, model: str, day: date, *, requests: int = 0, tokens: int = 0,
            audio_seconds: float = 0.0) -> None:
        usage = self.usage(provider, model, day)
        usage.requests += requests
        usage.tokens += max(0, tokens)
        usage.audio_seconds += max(0.0, audio_seconds)

    async def refresh(self, provider: str, model: str, day: date) -> None:
        pass

    async def aclose(self) -> None:
        pass


class PgQuota:
    def __init__(
        self,
        pool: DbPool,
        *,
        cache_ttl_s: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        background: bool = True,
    ) -> None:
        self.pool = pool
        self.cache_ttl_s = cache_ttl_s
        self._clock = clock
        self._background = background
        self._synced: dict[QuotaKey, tuple[int, int, float]] = {}  # totals from the DB at the last sync
        self._pending: dict[QuotaKey, DailyUsage] = {}  # added here, not yet sent
        self._fetched_at: dict[QuotaKey, float] = {}
        self._in_flight: set[QuotaKey] = set()
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self.db_calls = 0  # for tests: proves the cache saves round trips

    def usage(self, provider: str, model: str, day: date) -> DailyUsage:
        key = (provider, model, day)
        requests, tokens, audio = self._synced.get(key, (0, 0, 0.0))
        pending = self._pending.get(key) or DailyUsage(day=day)
        return DailyUsage(day=day, requests=requests + pending.requests, tokens=tokens + pending.tokens,
                          audio_seconds=audio + pending.audio_seconds)

    def add(self, provider: str, model: str, day: date, *, requests: int = 0, tokens: int = 0,
            audio_seconds: float = 0.0) -> None:
        pending = self._pending.setdefault((provider, model, day), DailyUsage(day=day))
        pending.requests += requests
        pending.tokens += max(0, tokens)
        pending.audio_seconds += max(0.0, audio_seconds)
        if self._background and self._task is None and not self._closed:
            self._task = asyncio.get_running_loop().create_task(self._loop(), name="llm-quota-sync")

    async def refresh(self, provider: str, model: str, day: date) -> None:
        key = (provider, model, day)
        if self._clock() - self._fetched_at.get(key, -1e9) < self.cache_ttl_s:
            return
        await self._sync(key)

    async def sync_all(self) -> None:
        """Send every pending delta (and re-read those totals)."""
        for key in [k for k, v in self._pending.items() if v.requests or v.tokens or v.audio_seconds]:
            await self._sync(key)

    async def aclose(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.sync_all()

    async def _sync(self, key: QuotaKey) -> None:
        if key in self._in_flight:
            return  # another request is already refreshing this model: use the cache meanwhile
        self._in_flight.add(key)
        # What we send now; adds during the await go to the new, empty entry.
        sent = self._pending.pop(key, DailyUsage(day=key[2]))
        try:
            async with service_connection(self.pool) as conn:
                cur = await conn.execute(
                    "select requests, tokens, audio_seconds from public.llm_quota_add(%s, %s, %s, %s, %s, %s)",
                    (key[0], key[1], key[2], sent.requests, sent.tokens, sent.audio_seconds),
                )
                row = await cur.fetchone()
            self.db_calls += 1
            if row is not None:
                self._synced[key] = (int(row["requests"]), int(row["tokens"]), float(row["audio_seconds"]))
        except Exception:  # noqa: BLE001  (quota tracking must never fail an LLM call)
            logger.warning("llm_quota_sync_failed key=%s:%s (kept locally, retried later)", key[0], key[1],
                           exc_info=True)
            self.add(*key, requests=sent.requests, tokens=sent.tokens, audio_seconds=sent.audio_seconds)
        finally:
            self._fetched_at[key] = self._clock()  # also after a failure: don't retry on every request
            self._in_flight.discard(key)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.cache_ttl_s)
            await self.sync_all()
