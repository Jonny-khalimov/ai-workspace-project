"""In-memory health and usage state for one provider+model.

In-memory is fine for one local process. With several workers/servers this
would move to Redis or the database.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

type Clock = Callable[[], float]

# Gemini's daily quotas reset at midnight Pacific time, so we count days the same way.
_QUOTA_TZ = ZoneInfo("America/Los_Angeles")


def quota_today() -> date:
    return datetime.now(_QUOTA_TZ).date()


class RateLimiter:
    """Client-side limiter: spaces requests evenly, at most `rpm` per minute.

    With rpm=10 requests start at least 6 seconds apart. Spacing is simpler than
    a token bucket and never bursts past the provider's per-minute limit.
    """

    def __init__(self, rpm: int | None, clock: Clock) -> None:
        self.interval_s = 60.0 / rpm if rpm else 0.0
        self._clock = clock
        self._next_free = 0.0

    def reserve(self, max_wait_s: float) -> float | None:
        """Book the next free slot and return how long to wait for it.

        Returns None (and books nothing) if the wait would be longer than
        `max_wait_s`; the gateway then tries the next model instead of waiting.
        """
        if self.interval_s == 0:
            return 0.0
        now = self._clock()
        start = max(now, self._next_free)
        wait = start - now
        if wait > max_wait_s:
            return None
        self._next_free = start + self.interval_s
        return wait


class TokenBudget:
    """Client-side tokens-per-minute (TPM) limit, as a sliding 60-second window.

    Before a call we book its estimated tokens. If the last 60 seconds plus this
    call would go over `tpm`, the caller must wait until enough old tokens have
    left the window. Example (TPM 30,000): 25K tokens sent 20s ago, a new 10K batch
    must wait 40s, until those 25K are more than a minute old.
    """

    WINDOW_S = 60.0

    def __init__(self, tpm: int | None, clock: Clock) -> None:
        self.tpm = tpm
        self._clock = clock
        self._entries: deque[tuple[float, int]] = deque()  # (time, tokens), oldest first

    def used(self) -> int:
        """Tokens booked in the current 60-second window."""
        self._expire(self._clock())
        return sum(tokens for _, tokens in self._entries)

    def reserve(self, tokens: int, max_wait_s: float) -> float | None:
        """Book `tokens` and return how long to wait first.

        Returns None (nothing booked) if the wait would exceed `max_wait_s`, or if
        `tokens` alone is bigger than the whole per-minute budget.
        """
        if not self.tpm or tokens <= 0:
            return 0.0
        if tokens > self.tpm:
            return None
        now = self._clock()
        self._expire(now)
        used = sum(t for _, t in self._entries)
        start = now
        # Walk the window oldest-first until enough tokens have expired.
        for booked_at, booked in self._entries:
            if used + tokens <= self.tpm:
                break
            used -= booked
            start = booked_at + self.WINDOW_S
        if self._entries:  # keep bookings in time order (a fair queue)
            start = max(start, self._entries[-1][0])
        wait = max(0.0, start - now)
        if wait > max_wait_s:
            return None
        self._entries.append((start, tokens))  # counted from when the call will actually start
        return wait

    def add(self, tokens: int) -> None:
        """Record extra tokens learned after a call (real usage above the estimate)."""
        if self.tpm and tokens > 0:
            last = self._entries[-1][0] if self._entries else 0.0
            self._entries.append((max(self._clock(), last), tokens))

    def _expire(self, now: float) -> None:
        while self._entries and self._entries[0][0] <= now - self.WINDOW_S:
            self._entries.popleft()


@dataclass
class DailyUsage:
    day: date
    requests: int = 0
    tokens: int = 0


@dataclass
class ModelState:
    limiter: RateLimiter
    usage: DailyUsage
    token_budget: TokenBudget = field(default_factory=lambda: TokenBudget(None, lambda: 0.0))
    cooldown_until: float = 0.0  # set after a 429
    circuit_open_until: float = 0.0  # set after repeated 5xx / timeouts
    consecutive_failures: int = 0
    last_error: str | None = None
    errors_total: int = 0
    successes_total: int = 0

    def usage_for(self, today: date) -> DailyUsage:
        """Usage for today; resets automatically when the day changes."""
        if self.usage.day != today:
            self.usage = DailyUsage(day=today)
        return self.usage
