"""Counts for the admin dashboard (table lease_events). Never an address, a text, a user or an IP."""

import logging
from typing import Literal

from core.db import DbPool, service_connection

logger = logging.getLogger(__name__)

type EventKind = Literal[
    "analysis", "check", "question", "export", "data_api", "rate_limited", "turnstile_failed", "injection_flagged",
]


class LeaseEvents:
    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def record(self, kind: EventKind, name: str = "", status: str = "ok", latency_ms: int | None = None) -> None:
        """Never raises: a lost count must not break a visitor's report."""
        try:
            async with service_connection(self.pool) as conn:
                await conn.execute(
                    "insert into public.lease_events (kind, name, status, latency_ms) values (%s, %s, %s, %s)",
                    (kind, name, status, latency_ms),
                )
        except Exception:  # noqa: BLE001
            logger.exception("lease_event_write_failed kind=%s", kind)

    async def data_call(self, api: str, status: str, latency_ms: int) -> None:
        await self.record("data_api", api, status, latency_ms)
