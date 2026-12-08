import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.dev_llm import router as dev_llm_router
from app.invites import router as invites_router
from app.me import router as me_router
from app.teams import router as teams_router
from apps.documents.agent import router as agent_router
from apps.documents.chat import router as chat_router
from apps.documents.router import router as documents_router
from apps.documents.search import router as search_router
from core.agents.service import open_checkpointer
from core.db import create_pool
from core.email import create_email_sender
from core.llm.gateway import LLMGateway
from core.retrieval.korean import get_analyzer
from core.storage import StorageClient

settings = get_settings()
logging.basicConfig(level=logging.INFO)
# HTTP client libraries log every request URL at INFO; keep them quiet.
for noisy in ("httpx", "httpx2", "google_genai", "openai"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create shared resources on startup, close them on shutdown."""
    # Built first: a broken LLM config (e.g. empty task chain) fails startup with a clear error.
    llm_gateway = LLMGateway.from_settings(settings)
    # Load Kiwi + the user dictionary once now (~1 s), not during the first upload or search.
    await asyncio.to_thread(get_analyzer)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)  # fail fast if the DB is down
    app.state.db_pool = pool
    app.state.llm_gateway = llm_gateway  # one shared instance; see get_llm_gateway
    app.state.storage = StorageClient(
        settings.supabase_url, settings.supabase_publishable_key, settings.documents_bucket
    )
    # Step 10: LangGraph checkpoints (own pool + schema) and the email sender (Mailpit / Resend).
    checkpointer, checkpoint_pool = await open_checkpointer(settings.database_url)
    app.state.agent_checkpointer = checkpointer
    app.state.email_sender = create_email_sender(settings)
    try:
        yield
    finally:
        await checkpoint_pool.close()
        await pool.close()
        await llm_gateway.aclose()
        await app.state.storage.aclose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],  # file downloads read the (Korean) file name
)

app.include_router(me_router)
app.include_router(documents_router)
app.include_router(search_router)
app.include_router(chat_router)
app.include_router(agent_router)
app.include_router(teams_router)
app.include_router(invites_router)
if settings.environment == "local":
    app.include_router(dev_llm_router)  # developer tools, never mounted outside local


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.environment,
        "time": datetime.now(UTC).isoformat(),
    }
