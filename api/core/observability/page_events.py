"""Counts of the public pages for the admin dashboard (tables lease_events and career_events).
Never an address, a text, a user or an IP."""

import logging
from typing import Literal

from psycopg import sql

from core.db import DbPool, service_connection

logger = logging.getLogger(__name__)

type EventKind = Literal[
    "analysis", "check", "question", "export", "data_api", "rate_limited", "turnstile_failed", "injection_flagged",
]


type EventTable = Literal["lease_events", "career_events"]


class PageEvents:
    def __init__(self, pool: DbPool, table: EventTable) -> None:
        self.pool = pool
        self._insert = sql.SQL("insert into public.{} (kind, name, status, latency_ms) values (%s, %s, %s, %s)").format(
            sql.Identifier(table))

    async def record(self, kind: EventKind, name: str = "", status: str = "ok", latency_ms: int | None = None) -> None:
        """Never raises: a lost count must not break a visitor's report."""
        try:
            async with service_connection(self.pool) as conn:
                await conn.execute(self._insert, (kind, name, status, latency_ms))
        except Exception:  # noqa: BLE001
            logger.exception("page_event_write_failed kind=%s", kind)

    async def data_call(self, api: str, status: str, latency_ms: int) -> None:
        await self.record("data_api", api, status, latency_ms)
