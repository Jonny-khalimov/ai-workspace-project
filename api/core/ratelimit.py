"""Request limits per user (or per IP for public endpoints), stored in Postgres.

Why Postgres and not memory: an in-memory counter forgets everything on restart and every
worker process has its own copy (4 workers = 4x the limit). One table + one SQL function
(`rate_limit_hit`, see the Step 11 migration) is shared by all processes and survives restarts.
The function inserts-or-increments in ONE statement, so it is atomic without locks in Python.

Fixed windows: "10 per minute" = at most 10 in 12:00:00-12:00:59, then the count restarts.
Simple to explain and to test; a burst at a window edge can reach 2x for a moment, which is
fine for these limits.

Usage in a router:
    @router.post("/chat", dependencies=[Depends(limit("chat_minute", "chat_day"))])
"""

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from app.config import Settings, get_settings
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, service_connection
from core.security.events import record_security_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limit:
    bucket: str  # e.g. "chat_minute"; part of the key in the table
    limit: int  # allowed hits per window
    window_s: int


@dataclass(frozen=True)
class Decision:
    allowed: bool
    hits: int  # hits in this window, including this one
    retry_after_s: int  # seconds until the window ends


class RateLimiter(Protocol):
    async def hit(self, limit: Limit, key: str) -> Decision: ...


class PgRateLimiter:
    """The real limiter: one atomic SQL call per check, with the backend's own role."""

    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def hit(self, limit: Limit, key: str) -> Decision:
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "select allowed, hits, retry_after_s from public.rate_limit_hit(%s, %s, %s, %s)",
                (limit.bucket, key, limit.limit, limit.window_s),
            )
            row = await cur.fetchone()
        assert row is not None
        return Decision(bool(row["allowed"]), int(row["hits"]), int(row["retry_after_s"]))


@dataclass
class MemoryRateLimiter:
    """Same fixed-window rules in memory. For offline tests only (no database)."""

    clock: Callable[[], float] = time.time
    _counts: dict[tuple[str, str, int], int] = field(default_factory=dict)

    async def hit(self, limit: Limit, key: str) -> Decision:
        now = self.clock()
        window = int(now // limit.window_s) * limit.window_s
        slot = (limit.bucket, key, window)
        self._counts[slot] = self._counts.get(slot, 0) + 1
        hits = self._counts[slot]
        return Decision(hits <= limit.limit, hits, max(1, int(window + limit.window_s - now + 0.999)))


def configured_limits(s: Settings) -> dict[str, Limit]:
    """Every named limit, from settings (so .env can change them)."""
    minute, hour, day = 60, 3600, 86400
    return {
        "chat_minute": Limit("chat_minute", s.chat_rate_limit_per_minute, minute),
        "chat_day": Limit("chat_day", s.chat_rate_limit_per_day, day),
        "agent_day": Limit("agent_day", s.agent_runs_per_day, day),
        "upload_hour": Limit("upload_hour", s.upload_rate_limit_per_hour, hour),
        "search_minute": Limit("search_minute", s.search_rate_limit_per_minute, minute),
        "worker_key_create_hour": Limit("worker_key_create_hour", s.worker_key_create_rate_limit_per_hour, hour),
        "worker_key_check_minute": Limit("worker_key_check_minute", s.worker_key_check_rate_limit_per_minute, minute),
        "worker_key_prefix_hour": Limit("worker_key_prefix_hour", s.worker_key_prefix_rate_limit_per_hour, hour),
        "invite_lookup_minute": Limit("invite_lookup_minute", s.invite_lookup_rate_limit_per_minute, minute),
        "auth_report_minute": Limit("auth_report_minute", s.auth_report_rate_limit_per_minute, minute),
        "logout_report_minute": Limit("logout_report_minute", s.logout_report_rate_limit_per_minute, minute),
        "activity_failures_hour": Limit("activity_failures_hour", s.activity_failures_per_org_per_hour, hour),
        "failed_signup_email_hour": Limit("failed_signup_email_hour", s.failed_signup_emails_per_hour, hour),
        "lease_attempt_minute": Limit("lease_attempt_minute", s.lease_attempts_per_minute_ip, minute),
        "lease_ip_day": Limit("lease_ip_day", s.lease_analyses_per_day_ip, day),
        "lease_user_day": Limit("lease_user_day", s.lease_analyses_per_day_user, day),
        "lease_total_day": Limit("lease_total_day", s.lease_analyses_per_day_total, day),
        "lease_ask_ip_day": Limit("lease_ask_ip_day", s.lease_questions_per_day_ip, day),
        "lease_ask_user_day": Limit("lease_ask_user_day", s.lease_questions_per_day_user, day),
        "lease_ask_total_day": Limit("lease_ask_total_day", s.lease_questions_per_day_total, day),
        "lease_session_checks": Limit("lease_session_checks", s.lease_checks_per_session, day),
        "lease_export_hour": Limit("lease_export_hour", s.lease_exports_per_hour_ip, hour),
        "career_attempt_minute": Limit("career_attempt_minute", s.career_attempts_per_minute_ip, minute),
        "career_ip_day": Limit("career_ip_day", s.career_analyses_per_day_ip, day),
        "career_user_day": Limit("career_user_day", s.career_analyses_per_day_user, day),
        "career_total_day": Limit("career_total_day", s.career_analyses_per_day_total, day),
        "career_ask_ip_day": Limit("career_ask_ip_day", s.career_questions_per_day_ip, day),
        "career_ask_user_day": Limit("career_ask_user_day", s.career_questions_per_day_user, day),
        "career_ask_total_day": Limit("career_ask_total_day", s.career_questions_per_day_total, day),
        "career_export_hour": Limit("career_export_hour", s.career_exports_per_hour_ip, hour),
        "hiring_upload_hour": Limit("hiring_upload_hour", s.hiring_uploads_per_hour, hour),
        "privacy_hour": Limit("privacy_hour", s.privacy_rate_limit_per_hour, hour),
    }


def get_rate_limiter(request: Request) -> RateLimiter:
    """FastAPI dependency: the limiter created at startup (tests can override it)."""
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def client_ip(request: Request, hops: int) -> str:
    """The client's IP. hops=0: the TCP peer. hops=N: the N-th X-Forwarded-For entry from the
    RIGHT. Each trusted proxy APPENDS the address it saw, so the right end is trustworthy and
    the left end is whatever the client wrote (spoofable: never use it for rate limits)."""
    if hops > 0:
        entries = [e.strip() for e in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if e.strip()]
        if len(entries) >= hops:
            return entries[-hops]
    return request.client.host if request.client else "unknown"


def ip_key(request: Request) -> str:
    """Public endpoints are limited per client IP. Stored hashed: the table holds no raw IPs."""
    host = client_ip(request, get_settings().forwarded_ip_hops)
    return "ip:" + hashlib.sha256(host.encode()).hexdigest()[:32]


def too_many(limit: Limit, retry_after_s: int) -> HTTPException:
    """429 with Retry-After and a code the UI turns into a Korean/English message."""
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        {
            "code": "rate_limited",
            "message": f"Too many requests. Please try again in {retry_after_s} seconds.",
            "retry_after": retry_after_s,
            "limit": limit.bucket,
        },
        headers={"Retry-After": str(retry_after_s)},
    )


async def enforce(
    limiter: RateLimiter,
    limits: list[Limit],
    key: str,
    *,
    pool: DbPool | None = None,
    user_id: UUID | None = None,
    org_id: UUID | None = None,
) -> None:
    """Count one hit on every limit; raise 429 for the first one that is exceeded.

    The first refused request of a window is a "burst" worth a security event; the rest of the
    window is not logged again (an attacker hammering us must not flood the events table)."""
    for limit in limits:
        decision = await limiter.hit(limit, key)
        if decision.allowed:
            continue
        if decision.hits == limit.limit + 1 and pool is not None:
            await record_security_event(
                pool, "rate_limited", user_id=user_id, org_id=org_id, severity="info",
                details={"limit": limit.bucket, "max": limit.limit, "window_s": limit.window_s},
            )
        raise too_many(limit, decision.retry_after_s)


def limit(*names: str) -> Callable[..., Awaitable[None]]:
    """Dependency for logged-in endpoints: the named limits, per user."""

    async def dependency(
        request: Request,
        user: Annotated[CurrentUser, Depends(get_current_user)],
        limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> None:
        limits = configured_limits(settings)
        await enforce(
            limiter, [limits[n] for n in names], f"user:{user.user_id}",
            pool=getattr(request.app.state, "db_pool", None), user_id=user.user_id,
        )

    return dependency


def limit_by_ip(*names: str) -> Callable[..., Awaitable[None]]:
    """Dependency for public endpoints: the named limits, per client IP."""

    async def dependency(
        request: Request,
        limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> None:
        limits = configured_limits(settings)
        await enforce(limiter, [limits[n] for n in names], ip_key(request),
                      pool=getattr(request.app.state, "db_pool", None))

    return dependency
