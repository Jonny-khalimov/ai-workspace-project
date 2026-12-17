import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.formparsers import MultiPartParser

from app.activity import router as activity_router
from app.admin_metrics.router import router as admin_metrics_router
from app.config import get_settings
from app.dev_llm import router as dev_llm_router
from app.health import router as health_router
from app.invites import router as invites_router
from app.me import router as me_router
from app.middleware import RequestContextMiddleware, TrustedHostExceptHealth
from app.privacy import router as privacy_router
from app.teams import router as teams_router
from app.worker_keys import router as worker_keys_router
from apps.career.router import router as career_router
from apps.career.service import CareerService
from apps.documents.agent import router as agent_router
from apps.documents.chat import router as chat_router
from apps.documents.router import router as documents_router
from apps.documents.search import router as search_router
from apps.documents.translation import router as translation_router
from apps.hiring.router import router as hiring_router
from apps.hiring.worker import HiringWorker
from apps.lease.router import router as lease_router
from apps.lease.service import LeaseService
from apps.meetings.router import router as meetings_router
from apps.meetings.worker import MeetingWorker, WorkerOptions
from core.agents.service import open_checkpointer
from core.career.engine import CareerEngine
from core.db import create_pool
from core.email import create_email_sender
from core.llm.gateway import LLMGateway
from core.observability.prometheus import MetricsMiddleware
from core.observability.prometheus import router as metrics_router
from core.observability.request_context import setup_logging
from core.ratelimit import PgRateLimiter
from core.retrieval.korean import get_analyzer
from core.storage import StorageClient

settings = get_settings()  # ENVIRONMENT=production + unsafe config -> startup fails right here
setup_logging(logging.DEBUG if settings.debug else logging.INFO)
# Uploads stay in memory. Starlette's default writes every file above 1 MB to a temporary file on
# disk; the lease page promises that a contract is never stored, not even for a second. The body
# limit of RequestContextMiddleware is the cap for the memory.
MultiPartParser.spool_max_size = settings.max_upload_mb * 1024 * 1024 + 1
# HTTP client libraries log every request URL at INFO; keep them quiet.
for noisy in ("httpx", "httpx2", "google_genai", "openai"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create shared resources on startup, close them on shutdown."""
    setup_logging(logging.DEBUG if settings.debug else logging.INFO)  # uvicorn configured its loggers by now
    # Built first: a broken LLM config (e.g. empty task chain) fails startup with a clear error.
    llm_gateway = LLMGateway.from_settings(settings)
    # Load Kiwi + the user dictionary once now (~1 s), not during the first upload or search.
    await asyncio.to_thread(get_analyzer)
    pool = create_pool(settings.database_url, max_size=settings.db_pool_max_size)
    await pool.open(wait=True, timeout=10)  # fail fast if the DB is down
    app.state.db_pool = pool
    # Step 13: usage rows -> llm_calls (batched), daily quota counters -> PostgreSQL (shared).
    llm_gateway.attach_database(
        pool,
        usage_batch_size=settings.llm_usage_batch_size,
        usage_flush_interval_s=settings.llm_usage_flush_interval_s,
        quota_cache_s=settings.llm_quota_cache_s,
    )
    app.state.llm_gateway = llm_gateway  # one shared instance; see get_llm_gateway
    app.state.rate_limiter = PgRateLimiter(pool)  # Step 11: shared by every process
    app.state.storage = StorageClient(
        settings.supabase_url, settings.supabase_publishable_key, settings.documents_bucket
    )
    app.state.meeting_storage = StorageClient(
        settings.supabase_url, settings.supabase_publishable_key, settings.meetings_bucket
    )
    # Step 10: LangGraph checkpoints (own pool + schema) and the email sender (core/email.py).
    checkpointer, checkpoint_pool = await open_checkpointer(
        settings.database_url, max_size=settings.checkpoint_pool_max_size
    )
    app.state.agent_checkpointer = checkpointer
    app.state.email_sender = create_email_sender(settings)
    app.state.lease = LeaseService(settings, llm_gateway, pool)  # Feature 4: the public lease checker
    career_engine = app.state.career_engine = CareerEngine(settings, llm_gateway)  # Feature 5: one engine, two doors
    app.state.career = CareerService(settings, llm_gateway, pool, career_engine)
    # Feature 3: works through the meeting jobs, first the ones a restart interrupted.
    app.state.meeting_worker = MeetingWorker(pool, llm_gateway, WorkerOptions.from_settings(settings))
    app.state.meeting_worker.start()
    app.state.hiring_worker = HiringWorker(pool, llm_gateway, career_engine, settings)
    app.state.hiring_worker.start()
    try:
        yield
    finally:
        await app.state.meeting_worker.aclose()  # first: gives its job back, for the next start
        await app.state.hiring_worker.aclose()
        await app.state.lease.aclose()
        await app.state.career.aclose()
        await career_engine.aclose()
        await checkpoint_pool.close()
        await llm_gateway.aclose()  # first: flushes queued usage rows + quota deltas while the pool is open
        await pool.close()
        await app.state.storage.aclose()
        await app.state.meeting_storage.aclose()


# Production: no interactive docs and no OpenAPI schema (a map of every endpoint for attackers).
docs_enabled = not settings.is_production
app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
    openapi_url="/openapi.json" if docs_enabled else None,
)

# Middleware: the LAST one added runs FIRST. Order of a request:
#   TrustedHost (wrong Host header -> 400, except GET /health for the platform's probe) -> CORS -> RequestContext (request id, body limit,
#   security headers, friendly 500) -> Metrics (Prometheus counters/timings) -> the route.
app.add_middleware(MetricsMiddleware)
app.add_middleware(
    RequestContextMiddleware,
    max_body_bytes=settings.max_request_body_kb * 1024,
    upload_max_bytes=settings.max_upload_mb * 1024 * 1024 + 64 * 1024,  # + room for the form fields
    upload_paths=("/documents", "/lease/extract", "/lease/export", "/career/analyze", "/career/ask", "/career/export", "/hiring/applicants"),
    production=settings.is_production,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,  # exact origins from settings; never "*" (checked in production)
    allow_credentials=False,  # we use Bearer tokens in a header, never cookies, for the API
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],  # PUT: add a member to a team
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["Content-Disposition", "Retry-After", "X-Request-ID"],  # file names, 429 waits, error ids
)
app.add_middleware(TrustedHostExceptHealth, allowed_hosts=settings.allowed_hosts)

app.include_router(health_router)
app.include_router(me_router)
app.include_router(privacy_router)
app.include_router(documents_router)
app.include_router(search_router)
app.include_router(chat_router)
app.include_router(agent_router)
app.include_router(translation_router)
app.include_router(meetings_router)
app.include_router(lease_router)
app.include_router(career_router)
app.include_router(hiring_router)
app.include_router(teams_router)
app.include_router(worker_keys_router)
app.include_router(invites_router)
app.include_router(activity_router)
app.include_router(admin_metrics_router)
app.include_router(metrics_router)  # GET /metrics: local only, or with X-Metrics-Token
if settings.environment == "local":
    app.include_router(dev_llm_router)  # developer tools, never mounted outside local
