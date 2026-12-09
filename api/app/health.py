"""Liveness and readiness.

GET /health  "is the process alive?"  Always 200 while the server runs. A container platform
             restarts the process when this fails.
GET /ready   "can it serve traffic?"  200 only if the database and Storage answer and at least
             one LLM provider is configured; otherwise 503. A load balancer stops sending users
             to an instance that is not ready (without restarting it).

No secrets, hosts or error texts in the output: just ok / fail per check.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Literal

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])
CHECK_TIMEOUT_S = 3.0

type CheckResult = Literal["ok", "fail"]


@router.get("/health")
def health() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "service": settings.app_name, "time": datetime.now(UTC).isoformat()}


async def _database(request: Request) -> CheckResult:
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return "fail"
    async with asyncio.timeout(CHECK_TIMEOUT_S), pool.connection() as conn:
        await conn.execute("select 1")
    return "ok"


async def _storage() -> CheckResult:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=CHECK_TIMEOUT_S) as client:
        response = await client.get(f"{settings.supabase_url.rstrip('/')}/storage/v1/version")
    return "ok" if response.status_code == 200 else "fail"


def _llm(request: Request) -> CheckResult:
    gateway = getattr(request.app.state, "llm_gateway", None)
    return "ok" if gateway is not None and gateway.providers else "fail"


async def _safe(name: str, check: "asyncio.Future[CheckResult] | asyncio.Task[CheckResult]") -> CheckResult:
    try:
        return await check
    except Exception:  # noqa: BLE001  (details in the log, never in the response)
        logger.warning("ready_check_failed check=%s", name, exc_info=True)
        return "fail"


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    database, storage = await asyncio.gather(
        _safe("database", asyncio.ensure_future(_database(request))),
        _safe("storage", asyncio.ensure_future(_storage())),
    )
    checks: dict[str, CheckResult] = {"database": database, "storage": storage, "llm": _llm(request)}
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks}, status_code=200 if ok else 503)
