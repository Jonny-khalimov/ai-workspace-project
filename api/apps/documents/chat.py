"""Chat API for the document assistant (login required).

POST   /chat                         -> text/event-stream (meta, status, sources, token, citations, done | error)
GET    /conversations                -> the user's conversations, newest first
GET    /conversations/{id}/messages  -> one conversation's messages
PATCH  /conversations/{id}           -> rename
DELETE /conversations/{id}
PATCH  /messages/{id}/feedback       -> 👍/👎 saved on the message AND sent to Langfuse as a score

Stop: the browser aborts the request. The answer runs in its own task that feeds a queue;
when the response goes away we cancel that task, and the answer service saves the partial
answer with status "stopped".
"""

import logging
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from apps.documents.agent import get_agent_service
from apps.documents.search import get_searcher
from apps.documents.sse import events_until_disconnect
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, user_connection
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.rag.cache import PgCacheBackend, SemanticCache
from core.agents.router import classify
from core.agents.service import AgentService
from core.rag.prompt import resolve_language
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import ConversationNotFoundError, ConversationOut, MessageOut, PgChatStore
from core.ratelimit import RateLimiter, configured_limits, enforce, get_rate_limiter, limit
from core.retrieval.search import HybridSearcher
from core.security.events import PgSecurityEvents

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=get_settings().chat_message_max_chars)
    conversation_id: UUID | None = None
    team_id: UUID | None = None  # omitted = all of the user's teams
    # "Ask about this document": search only these documents (their teams become the scope).
    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=20)
    # Ask the conversation's last question again: replaces the last answer, skips the cache.
    regenerate: bool = False
    # Feature 2: "내 문서 포함" / "Include my documents": also search MY private documents.
    include_private: bool = False


class RenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)


class FeedbackRequest(BaseModel):
    value: Literal[1, -1]
    comment: str | None = Field(default=None, max_length=1000)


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
    return AnswerService(
        gateway, searcher, PgChatStore(pool), cache, AnswerConfig.from_settings(settings), PgSecurityEvents(pool)
    )


async def my_team_ids(pool: DbPool, user: CurrentUser) -> list[UUID]:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select team_id from public.team_members where user_id = auth.uid()")
        return [row["team_id"] for row in await cur.fetchall()]


async def document_teams(pool: DbPool, user: CurrentUser, document_ids: list[UUID]) -> tuple[list[UUID], bool]:
    """Teams of the given READY documents, and whether any of them is one of MY private
    documents. 404 if any of them is missing or not visible (RLS: someone else's private
    document is simply not found)."""
    wanted = set(document_ids)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select id, team_id, owner_id from public.documents where id = any(%s) and status = 'ready'",
            (list(wanted),),
        )
        rows = await cur.fetchall()
    if {r["id"] for r in rows} != wanted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found or not ready.")
    return sorted({r["team_id"] for r in rows}, key=str), any(r["owner_id"] is not None for r in rows)


async def answer_language_preference(pool: DbPool, user: CurrentUser) -> str:
    """profiles.answer_language of the current user (auto | ko | en)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select answer_language from public.profiles where id = auth.uid()")
        row = await cur.fetchone()
    return str(row["answer_language"]) if row else "auto"


@router.post("/chat", dependencies=[Depends(limit("chat_minute", "chat_day"))])
async def chat(
    request: Request,
    body: ChatRequest,
    user: User,
    pool: Pool,
    service: Annotated[AnswerService, Depends(get_answer_service)],
    agent: Annotated[AgentService, Depends(get_agent_service)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> StreamingResponse:
    my_teams = await my_team_ids(pool, user)
    if not my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of any team.")
    if body.team_id is not None and body.team_id not in my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of this team.")
    team_ids = [body.team_id] if body.team_id else my_teams
    include_private = body.include_private
    if body.document_ids:
        # The documents decide the teams: a scoped question works whatever team is selected.
        team_ids, scoped_private = await document_teams(pool, user, body.document_ids)
        include_private = include_private or scoped_private
    # Feature 2: the answer language of THIS question (auto = the question's language).
    language = resolve_language(await answer_language_preference(pool, user), body.message)
    if body.regenerate and body.conversation_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "regenerate needs a conversation_id.")
    message = body.message.strip()
    # Step 10: Q&A pipeline or agent? (rules first, the fast model only when unclear, failure = qa)
    decision = await classify(message, gateway, timeout_s=settings.router_llm_timeout_s)
    logger.info("chat_route route=%s source=%s reason=%s", decision.route, decision.source, decision.reason)
    if decision.route == "agent":
        # Agent runs are expensive (several LLM calls each): their own daily limit.
        await enforce(limiter, [configured_limits(settings)["agent_day"]], f"user:{user.user_id}",
                      pool=request.app.state.db_pool, user_id=user.user_id)
        try:
            if body.regenerate and body.conversation_id is not None:
                await agent.chat_store.delete_last_turn(user.claims, body.conversation_id)
            agent_turn = await agent.start_turn(
                message, user.claims, team_ids, body.conversation_id, document_ids=body.document_ids,
                language=language, include_private=include_private,
            )
        except ConversationNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from exc
        return StreamingResponse(
            events_until_disconnect(agent.stream(agent_turn)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
    try:
        turn = await service.start_turn(
            message, user.claims, team_ids, body.conversation_id,
            document_ids=body.document_ids, regenerate=body.regenerate,
            language=language, include_private=include_private,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from exc
    return StreamingResponse(
        events_until_disconnect(service.stream(turn)),
        media_type="text/event-stream",
        # no-transform + X-Accel-Buffering: proxies must not buffer the stream.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def list_conversations(
    user: User,
    store: Annotated[PgChatStore, Depends(get_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit_: Annotated[int, Query(alias="limit", ge=1)] = 100,
) -> list[ConversationOut]:
    return await store.list_conversations(user.claims, min(limit_, settings.conversations_page_size_max))


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: UUID,
    user: User,
    store: Annotated[PgChatStore, Depends(get_store)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[MessageOut]:
    try:
        return await store.list_messages(user.claims, conversation_id, settings.messages_page_size_max)
    except ConversationNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from exc


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: UUID, body: RenameRequest, user: User, store: Annotated[PgChatStore, Depends(get_store)]
) -> dict[str, str]:
    title = " ".join(body.title.split())
    if not title:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The title is empty.")
    if not await store.rename_conversation(user.claims, conversation_id, title):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return {"id": str(conversation_id), "title": title}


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
