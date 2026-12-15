"""In-memory health and rate state for one provider+model.

Per-minute limits, cooldowns and the circuit breaker stay in memory (they only matter for a few
seconds). DAILY usage moved to PostgreSQL in Step 13 (core/llm/quota.py), so it survives restarts
and is shared by every process.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

type Clock = Callable[[], float]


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

    The same window also counts audio seconds per HOUR for speech-to-text (`window_s=3600`).
    """

    WINDOW_S = 60.0

    def __init__(self, tpm: int | None, clock: Clock, window_s: float = WINDOW_S) -> None:
        self.tpm = tpm
        self.window_s = window_s
        self._clock = clock
        self._entries: deque[tuple[float, int]] = deque()  # (time, tokens), oldest first

    def used(self) -> int:
        """Tokens booked in the current window."""
        self._expire(self._clock())
        return sum(tokens for _, tokens in self._entries)

    def reserve(self, tokens: int, max_wait_s: float) -> float | None:
        """Book `tokens` and return how long to wait first.

        Returns None (nothing booked) if the wait would exceed `max_wait_s`, or if
        `tokens` alone is bigger than the whole per-minute budget.
        """
        wait = self.wait_for(tokens)
        if wait is None or wait > max_wait_s:
            return None
        if self.tpm and tokens > 0:
            self._entries.append((self._clock() + wait, tokens))  # counted from when the call will start
        return wait

    def wait_for(self, tokens: int) -> float | None:
        """How long a call with `tokens` would have to wait now (nothing is booked).
        None = never: it is bigger than the whole budget."""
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
            start = booked_at + self.window_s
        if self._entries:  # keep bookings in time order (a fair queue)
            start = max(start, self._entries[-1][0])
        return max(0.0, start - now)

    def add(self, tokens: int) -> None:
        """Record extra tokens learned after a call (real usage above the estimate)."""
        if self.tpm and tokens > 0:
            last = self._entries[-1][0] if self._entries else 0.0
            self._entries.append((max(self._clock(), last), tokens))

    def _expire(self, now: float) -> None:
        while self._entries and self._entries[0][0] <= now - self.window_s:
            self._entries.popleft()


@dataclass
class DailyUsage:
    day: date
    requests: int = 0
    tokens: int = 0
    audio_seconds: float = 0.0


@dataclass
class ModelState:
    limiter: RateLimiter
    token_budget: TokenBudget = field(default_factory=lambda: TokenBudget(None, lambda: 0.0))
    audio_budget: TokenBudget = field(default_factory=lambda: TokenBudget(None, lambda: 0.0, 3600.0))
    cooldown_until: float = 0.0  # set after a 429
    circuit_open_until: float = 0.0  # set after repeated 5xx / timeouts
    consecutive_failures: int = 0
    last_error: str | None = None
    errors_total: int = 0
    successes_total: int = 0
