"""PostgreSQL connection pool and the "run queries as the user" helper."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Request
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

type DbConnection = AsyncConnection[DictRow]
type DbPool = AsyncConnectionPool[DbConnection]


def create_pool(database_url: str) -> DbPool:
    """Create the pool closed; it is opened in the app's lifespan."""
    return AsyncConnectionPool(
        database_url,
        connection_class=AsyncConnection[DictRow],
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=10,
        open=False,
    )


def get_pool(request: Request) -> DbPool:
    """FastAPI dependency: the pool stored on app.state at startup."""
    pool: DbPool = request.app.state.db_pool
    return pool


@asynccontextmanager
async def user_connection(pool: DbPool, claims: dict[str, Any]) -> AsyncIterator[DbConnection]:
    """Yield a connection where every query runs AS THE USER, so RLS applies.

    Inside one transaction we:
      1. switch to the `authenticated` role (the same role Supabase's API uses), and
      2. store the user's verified JWT claims, which `auth.uid()` reads.

    Both settings are LOCAL: they end with the transaction, so the next request
    that borrows this pooled connection never inherits this user's identity.
    """
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("set local role authenticated")
        await conn.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps(claims),),
        )
        yield conn


@asynccontextmanager
async def anon_connection(pool: DbPool) -> AsyncIterator[DbConnection]:
    """A connection with the `anon` role: what a logged-out visitor may do (almost nothing;
    only functions explicitly granted to anon, like the invite preview)."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("set local role anon")
        await conn.execute("select set_config('request.jwt.claims', '{}', true)")
        yield conn


@asynccontextmanager
async def service_connection(pool: DbPool) -> AsyncIterator[DbConnection]:
    """A connection with the backend's OWN rights (RLS does not apply), in one transaction.

    Only for writes users must not be able to do through the public API, such as the agent
    audit log (agent_actions) and shared caches. The caller MUST have checked ownership
    first (usually by reading the row through `user_connection`) and must put the verified
    user id into the row itself.
    """
    async with pool.connection() as conn, conn.transaction():
        yield conn
