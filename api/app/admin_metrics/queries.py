"""SQL for the admin dashboard. Every query runs on a `user_connection` AS THE ADMIN:

* answers (messages) come from public.admin_answer_rows(from, to): the database itself refuses
  non-admins and returns only the admin's organization (messages are private by RLS otherwise);
* documents come from public.admin_document_rows() (same rules);
* llm_calls are read directly: its RLS policy shows admins their organization's rows only.

Aggregations happen in PostgreSQL (count/filter, percentile_cont, date_trunc in Korean time), so
only small result sets travel to Python. All values are %(name)s parameters.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from app.admin_metrics.analytics import DateRange
from core.db import DbConnection

TZ = "Asia/Seoul"

# Answers of the range, optionally only questions asked in one team (the team is in metadata).
ANSWERS = """
  from public.admin_answer_rows(%(start)s, %(end)s) a
  where (%(team)s::uuid is null or coalesce(a.metadata -> 'team_ids', '[]'::jsonb) ? %(team)s::text)
"""
# llm_calls of the range (RLS adds: only my organization, only if I'm an admin).
CALLS = """
  from public.llm_calls c
  where c.created_at >= %(start)s and c.created_at < %(end)s
    and (%(team)s::uuid is null or c.team_id = %(team)s::uuid)
"""


def params(start: datetime, end: datetime, team: UUID | None) -> dict[str, Any]:
    return {"start": start, "end": end, "team": team, "tz": TZ}


async def fetch_all(conn: DbConnection, sql: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    cur = await conn.execute(sql, values)
    return [dict(r) for r in await cur.fetchall()]


async def fetch_one(conn: DbConnection, sql: str, values: dict[str, Any]) -> dict[str, Any]:
    cur = await conn.execute(sql, values)
    row = await cur.fetchone()
    return dict(row) if row else {}


async def answer_summary(conn: DbConnection, p: dict[str, Any]) -> dict[str, Any]:
    """Counts, rates and latency percentiles of the answers in the range.
    Latency only counts finished answers (complete / not_found): a stopped or failed answer's
    time says nothing about how fast we answer."""
    return await fetch_one(conn, f"""
        select count(*)::int as questions,
               count(distinct a.user_id)::int as active_users,
               count(*) filter (where a.status = 'complete')::int as complete,
               count(*) filter (where a.status = 'not_found')::int as not_found,
               count(*) filter (where a.status = 'stopped')::int as stopped,
               count(*) filter (where a.status = 'error')::int as error,
               count(*) filter (where a.cache_hit)::int as cache_hits,
               count(*) filter (where a.feedback = 1)::int as thumbs_up,
               count(*) filter (where a.feedback = -1)::int as thumbs_down,
               percentile_cont(0.5) within group (order by a.latency_ms)
                 filter (where a.status in ('complete', 'not_found')) as p50_ms,
               percentile_cont(0.95) within group (order by a.latency_ms)
                 filter (where a.status in ('complete', 'not_found')) as p95_ms,
               coalesce(sum(a.cost_usd), 0)::float as answers_cost_usd
        {ANSWERS}
    """, p)


async def llm_cost(conn: DbConnection, p: dict[str, Any]) -> dict[str, Any]:
    """Everything the organization's LLM calls would cost on paid tiers (answers AND document
    indexing / guard scans), plus tokens."""
    return await fetch_one(conn, f"""
        select coalesce(sum(c.estimated_cost_usd), 0)::float as cost_usd,
               coalesce(sum(c.tokens_in), 0)::bigint as tokens_in,
               coalesce(sum(c.tokens_out), 0)::bigint as tokens_out,
               count(*)::int as calls
        {CALLS}
    """, p)


async def document_counts(conn: DbConnection, team: UUID | None, before: datetime) -> dict[str, Any]:
    """Documents / chunks now, and how many documents existed at `before` (previous period end)."""
    return await fetch_one(conn, """
        select count(*)::int as documents,
               coalesce(sum(d.chunks), 0)::int as chunks,
               count(*) filter (where d.created_at < %(before)s)::int as documents_before,
               coalesce(sum(d.chunks) filter (where d.created_at < %(before)s), 0)::int as chunks_before
        from public.admin_document_rows() d
        where (%(team)s::uuid is null or d.team_id = %(team)s::uuid) and d.status = 'ready'
    """, {"team": team, "before": before})


async def daily_questions(conn: DbConnection, p: dict[str, Any]) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select (date_trunc('day', a.created_at at time zone %(tz)s))::date as day,
               count(*)::int as questions,
               count(*) filter (where a.status = 'not_found')::int as not_found,
               count(*) filter (where a.cache_hit)::int as cache_hits
        {ANSWERS}
        group by 1 order by 1
    """, p)


async def daily_latency(conn: DbConnection, p: dict[str, Any]) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select (date_trunc('day', a.created_at at time zone %(tz)s))::date as day,
               percentile_cont(0.5) within group (order by a.latency_ms) as p50_ms,
               percentile_cont(0.95) within group (order by a.latency_ms) as p95_ms
        {ANSWERS} and a.status in ('complete', 'not_found') and a.latency_ms is not null
        group by 1 order by 1
    """, p)


async def daily_cost_by_model(conn: DbConnection, p: dict[str, Any]) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select (date_trunc('day', c.created_at at time zone %(tz)s))::date as day, c.model,
               sum(c.estimated_cost_usd)::float as cost_usd
        {CALLS}
        group by 1, 2 order by 1, 2
    """, p)


async def daily_errors(conn: DbConnection, p: dict[str, Any]) -> list[dict[str, Any]]:
    """Failed model attempts by status, plus answers that ended in an error."""
    return await fetch_all(conn, f"""
        select (date_trunc('day', c.created_at at time zone %(tz)s))::date as day, c.status as type, count(*)::int as n
        {CALLS} and c.status in ('error', 'timeout', 'rate_limited')
        group by 1, 2
        union all
        select (date_trunc('day', a.created_at at time zone %(tz)s))::date, 'answer_error', count(*)::int
        {ANSWERS} and a.status = 'error'
        group by 1
        order by 1, 2
    """, p)


async def model_usage(conn: DbConnection, p: dict[str, Any]) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select c.provider, c.model,
               count(*)::int as attempts,
               count(*) filter (where c.status = 'ok')::int as ok,
               count(*) filter (where c.status = 'ok' and c.fallback_used)::int as fallbacks,
               count(*) filter (where c.status in ('error', 'timeout'))::int as errors,
               count(*) filter (where c.status = 'rate_limited')::int as rate_limited,
               count(*) filter (where c.status = 'stopped')::int as stopped,
               coalesce(avg(c.latency_ms) filter (where c.status = 'ok'), 0)::int as avg_latency_ms,
               coalesce(sum(c.tokens_in), 0)::bigint as tokens_in,
               coalesce(sum(c.tokens_out), 0)::bigint as tokens_out,
               coalesce(sum(c.estimated_cost_usd), 0)::float as cost_usd
        {CALLS}
        group by 1, 2 order by attempts desc
    """, p)


async def not_found_questions(conn: DbConnection, p: dict[str, Any], limit: int = 5000) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select a.question, a.created_at {ANSWERS} and a.status = 'not_found' and a.question is not null
        order by a.created_at desc limit {int(limit)}
    """, p)


async def negative_feedback(conn: DbConnection, p: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select a.id, a.created_at, a.question, a.content, a.feedback_comment, a.model, a.status
        {ANSWERS} and a.feedback = -1
        order by a.created_at desc limit {int(limit)}
    """, p)


async def slowest(conn: DbConnection, p: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select a.id, a.created_at, a.question, a.status, a.model, a.provider, a.latency_ms, a.cache_hit,
               a.cost_usd::float as cost_usd, a.metadata -> 'timings_ms' as timings_ms,
               a.metadata ->> 'request_id' as request_id
        {ANSWERS} and a.latency_ms is not null
        order by a.latency_ms desc limit {int(limit)}
    """, p)


async def calls_for_requests(conn: DbConnection, request_ids: list[str]) -> list[dict[str, Any]]:
    if not request_ids:
        return []
    return await fetch_all(conn, """
        select c.request_id, c.task, c.provider, c.model, c.status, c.attempt, c.fallback_used, c.latency_ms,
               c.tokens_in, c.tokens_out, c.estimated_cost_usd::float as cost_usd
        from public.llm_calls c where c.request_id = any(%(ids)s)
        order by c.created_at, c.id
    """, {"ids": request_ids})


async def problem_documents(conn: DbConnection, team: UUID | None, limit: int) -> list[dict[str, Any]]:
    return await fetch_all(conn, f"""
        select d.id, d.team_id, d.title, d.status, d.embedding_status, d.injection_scan_status,
               d.injection_flagged_chunks, d.error_message, d.chunks::int as chunks, d.updated_at
        from public.admin_document_rows() d
        where (%(team)s::uuid is null or d.team_id = %(team)s::uuid)
          and (d.status = 'failed' or d.embedding_status in ('partial', 'failed') or d.injection_flagged_chunks > 0)
        order by d.updated_at desc limit {int(limit)}
    """, {"team": team})


async def recent_error_rate(conn: DbConnection, since: datetime) -> dict[str, Any]:
    """Model attempts in the window and how many failed (error/timeout). Rate limits are left out:
    on free tiers they are expected and handled by fallback (the quota banner covers them)."""
    return await fetch_one(conn, """
        select count(*)::int as calls,
               count(*) filter (where c.status in ('error', 'timeout'))::int as failed
        from public.llm_calls c where c.created_at >= %(since)s
    """, {"since": since})


async def lease_usage(conn: DbConnection, r: DateRange) -> list[dict[str, Any]]:
    return await fetch_all(
        conn, "select day, kind, name, status, events, avg_latency_ms from public.lease_usage(%(start)s, %(end)s)",
        {"start": r.start, "end": r.end},
    )
