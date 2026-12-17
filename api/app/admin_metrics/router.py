"""Admin monitoring dashboard API (Step 13). Admins only.

GET /admin/metrics/overview      KPIs of the range + change vs the previous period of the same length
GET /admin/metrics/timeseries    daily series: questions | latency | cost | errors
GET /admin/metrics/models        usage share, fallback rate, error rate, avg latency per model
GET /admin/metrics/quota         today's usage vs the daily free-tier limit per model
GET /admin/metrics/alerts        banners: a model near its daily quota, a high error rate in the last hour
GET /admin/metrics/unanswered    most frequent "not found" questions (grouped by normalized text)
GET /admin/metrics/feedback      👎 answers with comment, question and answer preview
GET /admin/metrics/slow          slowest requests with stage timings and their LLM calls
GET /admin/metrics/lease         the PUBLIC lease page: analyses per day, refused requests, data-API calls
GET /admin/metrics/documents     failed, partially indexed and injection-flagged documents
(security events: GET /admin/security-events from Step 11)

Common query parameters: from, to (YYYY-MM-DD, inclusive, Korean days; max 90 days; default the
last 30 days) and team_id (optional).

Security, three layers: (1) this router checks the caller is an admin (clean 403 for members),
(2) the queries run AS the admin, where the database functions refuse non-admins and return only
their organization, (3) llm_calls RLS shows admins only their organization's rows. Every
question/answer/comment text returned goes through `preview()` (PII masked, shortened).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.admin_metrics import queries as q
from app.admin_metrics.analytics import DateRange, RangeError, change, group_questions, parse_range, preview, rate, summarize_lease
from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, service_connection, user_connection
from core.llm.catalog import get_spec
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.llm.quota import quota_day

router = APIRouter(prefix="/admin/metrics", tags=["admin-metrics"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Config = Annotated[Settings, Depends(get_settings)]
Gateway = Annotated[LLMGateway, Depends(get_llm_gateway)]


@dataclass(frozen=True)
class Admin:
    user: CurrentUser
    org_id: UUID


async def require_admin(user: User, pool: Pool) -> Admin:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select org_id, role from public.profiles where id = auth.uid()")
        row = await cur.fetchone()
    if row is None or row["role"] != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "not_admin", "message": "Only admins can see the dashboard."})
    return Admin(user=user, org_id=row["org_id"])


AdminDep = Annotated[Admin, Depends(require_admin)]


@dataclass(frozen=True)
class Filters:
    range: DateRange
    team_id: UUID | None


async def filters(
    admin: AdminDep,
    pool: Pool,
    settings: Config,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: Annotated[date | None, Query()] = None,
    team_id: Annotated[UUID | None, Query()] = None,
) -> Filters:
    try:
        date_range = parse_range(from_, to, max_days=settings.dashboard_max_range_days)
    except RangeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid_range", "message": str(exc)}) from exc
    if team_id is not None:
        async with user_connection(pool, admin.user.claims) as conn:  # RLS: teams of my organization
            cur = await conn.execute("select 1 from public.teams where id = %s", (team_id,))
            if await cur.fetchone() is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Team not found.")
    return Filters(date_range, team_id)


FiltersDep = Annotated[Filters, Depends(filters)]


async def _run[T](pool: DbPool, admin: Admin, work: Any) -> T:
    """Run `work(conn)` as the admin; database permission errors become clean HTTP errors."""
    try:
        async with user_connection(pool, admin.user.claims) as conn:
            result: T = await work(conn)
            return result
    except psycopg.Error as exc:
        raise_db_error(exc)


def _ms(value: Any) -> int | None:
    return None if value is None else int(round(float(value)))


def _range_json(r: DateRange) -> dict[str, str]:
    return {"from": r.first_day.isoformat(), "to": r.last_day.isoformat()}


# --- overview -------------------------------------------------------------------------------


def _kpis(answers: dict[str, Any], cost: dict[str, Any], docs: dict[str, Any] | None) -> dict[str, Any]:
    questions = answers.get("questions") or 0
    rated = (answers.get("thumbs_up") or 0) + (answers.get("thumbs_down") or 0)
    return {
        "questions": questions,
        "active_users": answers.get("active_users") or 0,
        "p50_latency_ms": _ms(answers.get("p50_ms")),
        "p95_latency_ms": _ms(answers.get("p95_ms")),
        "cache_hit_rate": rate(answers.get("cache_hits") or 0, questions),
        "thumbs_up": answers.get("thumbs_up") or 0,
        "thumbs_down": answers.get("thumbs_down") or 0,
        "thumbs_up_rate": rate(answers.get("thumbs_up") or 0, rated),
        "feedback_rate": rate(rated, questions),
        "estimated_cost_usd": round(cost.get("cost_usd") or 0.0, 6),
        "cost_per_question_usd": round((answers.get("answers_cost_usd") or 0.0) / questions, 6) if questions else None,
        "tokens_in": int(cost.get("tokens_in") or 0),
        "tokens_out": int(cost.get("tokens_out") or 0),
        "status": {k: answers.get(k) or 0 for k in ("complete", "not_found", "stopped", "error")},
        **({"documents": docs["documents"], "chunks": docs["chunks"]} if docs else {}),
    }


@router.get("/overview")
async def overview(admin: AdminDep, f: FiltersDep, pool: Pool) -> dict[str, Any]:
    cur_p = q.params(f.range.start, f.range.end, f.team_id)
    prev = f.range.previous()
    prev_p = q.params(prev.start, prev.end, f.team_id)

    async def work(conn: DbConnection) -> dict[str, Any]:
        docs = await q.document_counts(conn, f.team_id, f.range.start)
        current = _kpis(await q.answer_summary(conn, cur_p), await q.llm_cost(conn, cur_p), docs)
        previous = _kpis(await q.answer_summary(conn, prev_p), await q.llm_cost(conn, prev_p),
                         {"documents": docs["documents_before"], "chunks": docs["chunks_before"]})
        return {"current": current, "previous": previous}

    data = await _run(pool, admin, work)
    current, previous = data["current"], data["previous"]
    compared = ("questions", "active_users", "p50_latency_ms", "p95_latency_ms", "cache_hit_rate", "thumbs_up_rate",
                "estimated_cost_usd", "cost_per_question_usd", "documents", "chunks")
    return {
        "range": _range_json(f.range),
        "previous_range": _range_json(prev),
        "team_id": f.team_id,
        "kpis": current,
        "previous": previous,
        "change": {k: change(current.get(k), previous.get(k)) for k in compared},
    }


# --- time series ----------------------------------------------------------------------------


@router.get("/timeseries")
async def timeseries(
    admin: AdminDep,
    f: FiltersDep,
    pool: Pool,
    metric: Annotated[Literal["questions", "latency", "cost", "errors"], Query()] = "questions",
    interval: Annotated[Literal["day"], Query()] = "day",
) -> dict[str, Any]:
    p = q.params(f.range.start, f.range.end, f.team_id)
    loaders = {
        "questions": q.daily_questions, "latency": q.daily_latency,
        "cost": q.daily_cost_by_model, "errors": q.daily_errors,
    }
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: loaders[metric](conn, p))
    days = f.range.day_list()
    points: list[dict[str, Any]]
    series: list[str] = []
    if metric == "questions":
        by_day = {r["day"]: r for r in rows}
        points = [{"day": d.isoformat(), **{k: (by_day.get(d) or {}).get(k, 0) for k in ("questions", "not_found", "cache_hits")}}
                  for d in days]
    elif metric == "latency":
        by_day = {r["day"]: r for r in rows}
        points = [{"day": d.isoformat(), "p50_ms": _ms((by_day.get(d) or {}).get("p50_ms")),
                   "p95_ms": _ms((by_day.get(d) or {}).get("p95_ms"))} for d in days]
    else:  # cost by model / errors by type: one key per series, missing days = 0
        key = "model" if metric == "cost" else "type"
        value = "cost_usd" if metric == "cost" else "n"
        series = sorted({r[key] for r in rows})
        cells = {(r["day"], r[key]): r[value] for r in rows}
        points = [{"day": d.isoformat(), **{s: round(cells.get((d, s), 0), 8) for s in series}} for d in days]
    return {"metric": metric, "interval": interval, "range": _range_json(f.range), "series": series, "points": points}


# --- models + quota + alerts ----------------------------------------------------------------


@router.get("/models")
async def models(admin: AdminDep, f: FiltersDep, pool: Pool) -> dict[str, Any]:
    p = q.params(f.range.start, f.range.end, f.team_id)
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: q.model_usage(conn, p))
    total_ok = sum(r["ok"] for r in rows)
    fallbacks = sum(r["fallbacks"] for r in rows)
    attempts = sum(r["attempts"] for r in rows)
    return {
        "range": _range_json(f.range),
        "total_calls": total_ok,
        "fallback_rate": rate(fallbacks, total_ok),
        "error_rate": rate(sum(r["errors"] for r in rows), attempts),
        "models": [
            {
                **r,
                "share": rate(r["ok"], total_ok),
                "fallback_rate": rate(r["fallbacks"], r["ok"]),
                "error_rate": rate(r["errors"], r["attempts"]),
                "cost_usd": round(r["cost_usd"], 6),
            }
            for r in rows
        ],
    }


async def _quota_rows(pool: DbPool, gateway: LLMGateway) -> list[dict[str, Any]]:
    """Today's usage per configured model, read from the shared PostgreSQL counters (the same
    numbers every process uses), with the catalog's free-tier daily limits."""
    refs = {ref.key: ref for chain in gateway.chains.values() for ref in chain}
    if gateway.embedding:
        refs[gateway.embedding.key] = gateway.embedding
    keys = [(r.provider, r.model, quota_day(r.provider)) for r in refs.values()]
    async with service_connection(pool) as conn:  # backend-only table (not organization data)
        cur = await conn.execute(
            "select provider, model, day, requests, tokens, audio_seconds from public.llm_quota_usage "
            "where (provider, model, day) in (select * from unnest(%s::text[], %s::text[], %s::date[]))",
            ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]),
        )
        used = {(r["provider"], r["model"]): r for r in await cur.fetchall()}
    rows = []
    for ref in refs.values():
        spec = get_spec(ref.model)
        u = used.get((ref.provider, ref.model), {})
        requests, tokens = int(u.get("requests", 0)), int(u.get("tokens", 0))
        audio = round(float(u.get("audio_seconds", 0)))  # speech-to-text is limited in seconds of audio
        limits = ((requests, spec.requests_per_day), (tokens, spec.tokens_per_day), (audio, spec.audio_seconds_per_day))
        ratios = [x for x in (rate(used_, int(limit_ or 0)) for used_, limit_ in limits) if x is not None]
        rows.append({
            "provider": ref.provider, "model": ref.model, "day": quota_day(ref.provider).isoformat(),
            "requests": requests, "requests_per_day": spec.requests_per_day,
            "tokens": tokens, "tokens_per_day": spec.tokens_per_day,
            "audio_seconds": audio, "audio_seconds_per_day": spec.audio_seconds_per_day,
            "ratio": max(ratios) if ratios else None,  # the tightest of the limits
        })
    return sorted(rows, key=lambda r: -(r["ratio"] or 0))


@router.get("/quota")
async def quota(admin: AdminDep, pool: Pool, gateway: Gateway, settings: Config) -> dict[str, Any]:
    return {
        "models": await _quota_rows(pool, gateway),
        "cap_ratio": gateway.policy.daily_cap_ratio,  # the gateway stops using a model here
        "warning_ratio": settings.dashboard_quota_warning_ratio,
    }


@router.get("/alerts")
async def alerts(admin: AdminDep, pool: Pool, gateway: Gateway, settings: Config) -> dict[str, Any]:
    quota_rows = await _quota_rows(pool, gateway)
    near = [r for r in quota_rows if (r["ratio"] or 0) >= settings.dashboard_quota_warning_ratio]
    since = datetime.now(UTC) - timedelta(hours=1)
    recent: dict[str, Any] = await _run(pool, admin, lambda conn: q.recent_error_rate(conn, since))
    calls, failed = recent.get("calls", 0), recent.get("failed", 0)
    error_rate = rate(failed, calls)
    high = calls >= settings.dashboard_error_rate_min_calls and (error_rate or 0) > settings.dashboard_error_rate_threshold
    return {
        "quota": [{"provider": r["provider"], "model": r["model"], "ratio": r["ratio"]} for r in near],
        "error_rate": {"calls": calls, "failed": failed, "rate": error_rate,
                       "threshold": settings.dashboard_error_rate_threshold, "alert": high},
    }


# --- tables ---------------------------------------------------------------------------------


@router.get("/unanswered")
async def unanswered(
    admin: AdminDep, f: FiltersDep, pool: Pool, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    p = q.params(f.range.start, f.range.end, f.team_id)
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: q.not_found_questions(conn, p))
    groups = group_questions(((r["question"], r["created_at"]) for r in rows), limit=limit)
    return {
        "range": _range_json(f.range),
        "total_not_found": len(rows),
        "groups": [
            {"question": g.question, "count": g.count, "last_asked": g.last_asked, "examples": g.examples}
            for g in groups
        ],
    }


@router.get("/feedback")
async def feedback(
    admin: AdminDep, f: FiltersDep, pool: Pool, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> dict[str, Any]:
    p = q.params(f.range.start, f.range.end, f.team_id)
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: q.negative_feedback(conn, p, limit))
    return {
        "items": [
            {
                "message_id": r["id"], "created_at": r["created_at"], "model": r["model"], "status": r["status"],
                "question": preview(r["question"]), "answer": preview(r["content"], 300),
                "comment": preview(r["feedback_comment"], 500) or None,
            }
            for r in rows
        ]
    }


@router.get("/slow")
async def slow(
    admin: AdminDep, f: FiltersDep, pool: Pool, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    p = q.params(f.range.start, f.range.end, f.team_id)

    async def work(conn: DbConnection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        rows = await q.slowest(conn, p, limit)
        calls = await q.calls_for_requests(conn, [r["request_id"] for r in rows if r["request_id"]])
        return rows, calls

    rows, calls = await _run(pool, admin, work)
    by_request: dict[str, list[dict[str, Any]]] = {}
    for c in calls:
        by_request.setdefault(c.pop("request_id"), []).append(c)
    return {
        "items": [
            {
                "message_id": r["id"], "created_at": r["created_at"], "question": preview(r["question"]),
                "status": r["status"], "model": r["model"], "provider": r["provider"], "latency_ms": r["latency_ms"],
                "cache_hit": r["cache_hit"], "cost_usd": r["cost_usd"], "request_id": r["request_id"],
                "timings_ms": r["timings_ms"] or {},
                "llm_calls": by_request.get(r["request_id"] or "", []),
            }
            for r in rows
        ]
    }


@router.get("/documents")
async def documents(
    admin: AdminDep, pool: Pool, team_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: q.problem_documents(conn, team_id, limit))
    items = []
    for r in rows:
        problems = []
        if r["status"] == "failed":
            problems.append("failed")
        if r["embedding_status"] in ("partial", "failed"):
            problems.append(f"embedding_{r['embedding_status']}")
        if r["injection_flagged_chunks"]:
            problems.append("injection_flagged")
        items.append({**r, "title": preview(r["title"], 120), "error_message": preview(r["error_message"], 300) or None,
                      "problems": problems})
    return {"items": items}


@router.get("/lease")
async def lease(admin: AdminDep, f: FiltersDep, pool: Pool) -> dict[str, Any]:
    """Public usage, all visitors together. Counts only: the page stores nothing else."""
    rows: list[dict[str, Any]] = await _run(pool, admin, lambda conn: q.lease_usage(conn, f.range))
    return {"range": _range_json(f.range), **summarize_lease(rows, f.range)}
