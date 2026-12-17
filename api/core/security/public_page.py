"""Guardrails of the pages that work without a login (/lease and /career)."""

from typing import Any, Literal

from fastapi import HTTPException, Request

from core.auth import CurrentUser
from core.observability.page_events import PageEvents
from core.observability.usage import bind_usage
from core.ratelimit import RateLimiter, configured_limits, enforce, ip_key
from core.security.events import record_security_event
from core.security.turnstile import Verifier


class PageGuard:
    """Limits for one request: per visitor first, then the cap for everybody together.

    A login only gives higher limits. It is NOT written to llm_calls or security_events: an employer's
    admin must not see that an employee has checked a lease or is looking for another job."""

    def __init__(self, page: Literal["lease", "career"], request: Request, settings: Any, events: PageEvents, limiter: RateLimiter,
                 user: CurrentUser | None) -> None:
        bind_usage(user_id=None)  # no trace of WHO used the page
        self.page, self.settings, self.events, self.limiter = page, settings, events, limiter
        self.ip = ip_key(request)
        self.user = user

    async def hit(self, name: str, key: str) -> None:
        limit = configured_limits(self.settings)[name]
        try:
            await enforce(self.limiter, [limit], key, pool=self.events.pool)
        except HTTPException:
            await self.events.record("rate_limited", name)
            raise

    async def hit_daily(self, prefix: str) -> None:
        if self.user:
            await self.hit(f"{prefix}_user_day", f"user:{self.user.user_id}")
        else:
            await self.hit(f"{prefix}_ip_day", self.ip)
        await self.hit(f"{prefix}_total_day", "all")

    async def check_person(self, verifier: Verifier, token: str) -> None:
        verdict = await verifier.verify(token)
        if verdict == "unavailable":
            raise HTTPException(503, {"code": "turnstile_unavailable", "message": "The bot check is not available. Please try again."})
        if verdict == "failed":
            await self.events.record("turnstile_failed")
            await record_security_event(self.events.pool, "turnstile_failed", severity="info", details={"page": self.page})
            raise HTTPException(403, {"code": "turnstile_failed", "message": "The bot check failed. Please try again."})
