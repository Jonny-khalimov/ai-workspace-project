"""Security events: a small audit table for things an admin should know about.

    canary_leak          the model tried to reveal its system prompt (answer blocked)
    blocked_recipient    the agent proposed an email/calendar recipient outside the allowlist
    injection_flagged    Prompt Guard flagged chunks of an uploaded document
    injection_action     the agent proposed an email/calendar action after reading flagged text
    rate_limited         a user hit a rate limit (logged once per window, not per request)
    worker_key_failed    an employee key was rejected (unknown, wrong email/company, expired, ...)
    login_failed         a failed login for an address that belongs to no organization
    turnstile_failed     the public lease page: Cloudflare says "probably a bot"
    account_deleted / organization_deleted / retention_purge   privacy operations

Written with the backend's own role (users can't write or delete events); admins read their
organization's events through RLS. Details are masked (no emails, phones, tokens) and must
never contain document text or prompts.
"""

import logging
from typing import Any, Literal
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbPool, service_connection
from core.observability.request_context import get_request_id
from core.security.pii import mask_value

logger = logging.getLogger("security")

type EventType = Literal[
    "canary_leak", "blocked_recipient", "injection_flagged", "injection_action", "rate_limited",
    "worker_key_failed", "login_failed", "account_deleted", "organization_deleted", "retention_purge",
    "turnstile_failed",
]
type Severity = Literal["info", "warning", "critical"]


async def record_security_event(
    pool: DbPool,
    type_: EventType,
    *,
    org_id: UUID | None = None,
    user_id: UUID | None = None,
    severity: Severity = "warning",
    details: dict[str, Any] | None = None,
) -> None:
    """Insert one event. Never raises: a failed audit write must not break the request
    (it is still in the server log)."""
    safe = mask_value(details or {})
    logger.warning("security_event type=%s severity=%s org=%s user=%s details=%s",
                   type_, severity, org_id, user_id, safe)
    try:
        async with service_connection(pool) as conn:
            await conn.execute(
                """
                insert into public.security_events (type, severity, org_id, user_id, request_id, details)
                values (%s, %s,
                        coalesce(%s::uuid, (select org_id from public.profiles where id = %s::uuid)),
                        (select id from public.profiles where id = %s::uuid), %s, %s)
                """,
                (type_, severity, org_id, user_id, user_id, get_request_id(), Jsonb(safe)),
            )
    except Exception:  # noqa: BLE001
        logger.exception("security_event_write_failed type=%s", type_)


class PgSecurityEvents:
    """Adapter for services that only know the user's JWT claims (the answer service, the agent)."""

    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def record(self, type_: str, claims: dict[str, Any], details: dict[str, Any]) -> None:
        sub = claims.get("sub")
        await record_security_event(
            self.pool, type_,  # type: ignore[arg-type]
            user_id=UUID(sub) if sub else None,
            severity="critical" if type_ == "canary_leak" else "warning",
            details=details,
        )
