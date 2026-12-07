"""Chat API for the document assistant (login required).

POST   /chat                         -> text/event-stream (meta, status, sources, token, citations, done | error)
GET    /conversations                -> the user's conversations, newest first
GET    /conversations/{id}/messages  -> one conversation's messages
DELETE /conversations/{id}
PATCH  /messages/{id}/feedback       -> 👍/👎 saved on the message AND sent to Langfuse as a score

Stop: the browser aborts the request. The answer runs in its own task that feeds a queue;
when the response goes away we cancel that task, and the answer service saves the partial
answer with status "stopped".
"""

import asyncio
import json
import logging
import math
from collections.abc import AsyncIterator
from datetime import timedelta
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from apps.documents.search import get_searcher
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, user_connection
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.rag.cache import PgCacheBackend, SemanticCache
from core.rag.service import AnswerConfig, AnswerService, ChatEvent
from core.rag.store import ConversationNotFoundError, ConversationOut, MessageOut, PgChatStore
from core.ratelimit import SlidingWindowLimiter
from core.retrieval.search import HybridSearcher

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: UUID | None = None
    team_id: UUID | None = None  # omitted = all of the user's teams


class FeedbackRequest(BaseModel):
    value: Literal[1, -1]
    comment: str | None = Field(default=None, max_length=1000)


@lru_cache
def get_chat_limiter() -> SlidingWindowLimiter:
    return SlidingWindowLimiter(get_settings().chat_rate_limit_per_minute, window_s=60.0)


def get_store(pool: Pool) -> PgChatStore:
    return PgChatStore(pool)


def get_answer_service(
    pool: Pool,
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    searcher: Annotated[HybridSearcher, Depends(get_searcher)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AnswerService:
    cache = (
        SemanticCache(
            PgCacheBackend(pool),
            threshold=settings.semantic_cache_threshold,
            ttl=timedelta(days=settings.semantic_cache_ttl_days),
        )
        if settings.semantic_cache_enabled
        else None
    )
    return AnswerService(gateway, searcher, PgChatStore(pool), cache, AnswerConfig.from_settings(settings))


def rate_limit(user: User, limiter: Annotated[SlidingWindowLimiter, Depends(get_chat_limiter)]) -> None:
    retry_after = limiter.check(str(user.user_id))
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many questions. Please wait a moment.",
            headers={"Retry-After": str(math.ceil(retry_after))},
        )


def sse(event: ChatEvent) -> str:
    """One Server-Sent Event. `data` is always one line of JSON."""
    return f"event: {event.event}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


# Running answer tasks. asyncio only keeps weak references to tasks, so we hold them here.
_running: set[asyncio.Task[None]] = set()


async def events_until_disconnect(events: AsyncIterator[ChatEvent]) -> AsyncIterator[str]:
    """Run `events` in its own task and relay them as SSE text.

    When the client disconnects, Starlette cancels the response; this generator's `finally`
    then cancels the producer task, which raises CancelledError inside the answer service at
    whatever it is waiting for (usually the next LLM token), and it saves a "stopped" answer.
    """
    queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for event in events:
                queue.put_nowait(event)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(produce())
    _running.add(task)
    task.add_done_callback(_running.discard)
    try:
        while (event := await queue.get()) is not None:
            yield sse(event)
    finally:
        if not task.done():
            logger.info("chat_client_disconnected cancelling the answer")
            task.cancel()


async def my_team_ids(pool: DbPool, user: CurrentUser) -> list[UUID]:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select team_id from public.team_members where user_id = auth.uid()")
        return [row["team_id"] for row in await cur.fetchall()]


@router.post("/chat", dependencies=[Depends(rate_limit)])
async def chat(
    body: ChatRequest,
    user: User,
    pool: Pool,
    service: Annotated[AnswerService, Depends(get_answer_service)],
) -> StreamingResponse:
    my_teams = await my_team_ids(pool, user)
    if not my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of any team.")
    if body.team_id is not None and body.team_id not in my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of this team.")
    team_ids = [body.team_id] if body.team_id else my_teams
    try:
        turn = await service.start_turn(body.message.strip(), user.claims, team_ids, body.conversation_id)
    except ConversationNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from exc
    return StreamingResponse(
        events_until_disconnect(service.stream(turn)),
        media_type="text/event-stream",
        # no-transform + X-Accel-Buffering: proxies must not buffer the stream.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def list_conversations(user: User, store: Annotated[PgChatStore, Depends(get_store)]) -> list[ConversationOut]:
    return await store.list_conversations(user.claims)


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: UUID, user: User, store: Annotated[PgChatStore, Depends(get_store)]
) -> list[MessageOut]:
    try:
        return await store.list_messages(user.claims, conversation_id)
    except ConversationNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from exc


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: UUID, user: User, store: Annotated[PgChatStore, Depends(get_store)]
) -> Response:
    if not await store.delete_conversation(user.claims, conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/messages/{message_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def message_feedback(
    message_id: UUID,
    body: FeedbackRequest,
    user: User,
    store: Annotated[PgChatStore, Depends(get_store)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
) -> Response:
    trace_id = await store.save_feedback(user.claims, message_id, body.value, body.comment)
    if trace_id is False:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    if trace_id:
        gateway.tracer.score(trace_id, "user_feedback", float(body.value), body.comment)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
