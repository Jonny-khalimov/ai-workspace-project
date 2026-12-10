"""Conversations and messages (shared core). Every read and write runs AS THE USER, so RLS
decides: a user only ever sees their own conversations and their messages."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from core.db import DbPool, user_connection
from core.rag.citations import Citation
from core.retrieval.query import HistoryMessage

type Claims = dict[str, Any]
type MessageStatus = Literal["complete", "stopped", "error", "not_found"]

TITLE_CHARS = 40
# Only answers that really happened are useful context for a follow-up question.
HISTORY_STATUSES = ("complete", "not_found")


class ConversationNotFoundError(Exception):
    """The conversation does not exist, or belongs to someone else (RLS hides it)."""


def make_title(question: str, max_chars: int = TITLE_CHARS) -> str:
    """First question, trimmed (no LLM call)."""
    flat = " ".join(question.split())
    return flat if len(flat) <= max_chars else flat[: max_chars - 1].rstrip() + "…"


@dataclass
class AssistantRecord:
    """Everything saved for one assistant answer."""

    id: UUID
    content: str
    status: MessageStatus
    citations: list[Citation] = field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
    cost_usd: float | None = None
    cache_hit: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class ConversationOut(BaseModel):
    id: UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: MessageStatus
    citations: list[Citation]
    model: str | None
    cache_hit: bool
    feedback: int | None
    related: list[Citation]  # "not found" answers: the closest passages (not citations)
    uncited: bool
    agent: dict[str, Any] | None = None  # Step 10: agent run (steps, artifacts, approval)
    answer_language: Literal["ko", "en"] | None = None  # Feature 2: hover cards translate snippets for "en"
    created_at: datetime


class ChatStore(Protocol):
    async def ensure_conversation(self, claims: Claims, conversation_id: UUID | None, title: str) -> tuple[UUID, bool]:
        """Return (id, created). Raises ConversationNotFoundError for an unknown / foreign id."""
        ...

    async def load_history(self, claims: Claims, conversation_id: UUID, max_messages: int) -> list[HistoryMessage]: ...

    async def add_user_message(self, claims: Claims, conversation_id: UUID, message_id: UUID, content: str) -> None: ...

    async def add_assistant_message(self, claims: Claims, conversation_id: UUID, record: AssistantRecord) -> None: ...

    async def delete_last_turn(self, claims: Claims, conversation_id: UUID) -> None:
        """Remove the last question and its answer (before asking it again: "regenerate")."""
        ...

    async def rename_conversation(self, claims: Claims, conversation_id: UUID, title: str) -> bool: ...


class PgChatStore:
    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def ensure_conversation(self, claims: Claims, conversation_id: UUID | None, title: str) -> tuple[UUID, bool]:
        async with user_connection(self.pool, claims) as conn:
            if conversation_id is not None:
                cur = await conn.execute("select id from public.conversations where id = %s", (conversation_id,))
                if await cur.fetchone() is None:
                    raise ConversationNotFoundError(str(conversation_id))
                return conversation_id, False
            cur = await conn.execute(
                "insert into public.conversations (org_id, user_id, title) "
                "values (public.current_org_id(), auth.uid(), %s) returning id",
                (title,),
            )
            row = await cur.fetchone()
        assert row is not None
        new_id: UUID = row["id"]
        return new_id, True

    async def load_history(self, claims: Claims, conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                """
                select role, content from (
                    select role, content, created_at from public.messages
                    where conversation_id = %s and role in ('user', 'assistant')
                          and (role = 'user' or status = any(%s))
                    order by created_at desc
                    limit %s
                ) recent order by created_at
                """,
                (conversation_id, list(HISTORY_STATUSES), max_messages),
            )
            rows = await cur.fetchall()
        return [HistoryMessage(role=r["role"], content=r["content"][:4000]) for r in rows]

    async def add_user_message(self, claims: Claims, conversation_id: UUID, message_id: UUID, content: str) -> None:
        async with user_connection(self.pool, claims) as conn:
            await conn.execute(
                "insert into public.messages (id, conversation_id, role, content) values (%s, %s, 'user', %s)",
                (message_id, conversation_id, content),
            )

    async def add_assistant_message(self, claims: Claims, conversation_id: UUID, record: AssistantRecord) -> None:
        async with user_connection(self.pool, claims) as conn:
            await conn.execute(
                """
                insert into public.messages
                    (id, conversation_id, role, content, citations, model, provider, tokens_in, tokens_out,
                     latency_ms, cost_usd, status, cache_hit, metadata)
                values (%s, %s, 'assistant', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    record.id,
                    conversation_id,
                    record.content,
                    Jsonb([c.model_dump(mode="json") for c in record.citations]),
                    record.model,
                    record.provider,
                    record.tokens_in,
                    record.tokens_out,
                    record.latency_ms,
                    record.cost_usd,
                    record.status,
                    record.cache_hit,
                    Jsonb(record.metadata),
                ),
            )

    # --- reads / writes used by the API (not by the answer service) -------------------

    async def delete_last_turn(self, claims: Claims, conversation_id: UUID) -> None:
        async with user_connection(self.pool, claims) as conn:
            await conn.execute(
                """
                delete from public.messages
                where conversation_id = %(c)s and created_at >= (
                    select max(created_at) from public.messages where conversation_id = %(c)s and role = 'user'
                )
                """,
                {"c": conversation_id},
            )

    async def rename_conversation(self, claims: Claims, conversation_id: UUID, title: str) -> bool:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "update public.conversations set title = %s where id = %s returning id", (title, conversation_id)
            )
            return await cur.fetchone() is not None

    async def list_conversations(self, claims: Claims, limit: int = 200) -> list[ConversationOut]:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select id, title, created_at, updated_at from public.conversations "
                "order by updated_at desc limit %s",
                (limit,),
            )
            return [ConversationOut(**r) for r in await cur.fetchall()]

    async def list_messages(self, claims: Claims, conversation_id: UUID, limit: int = 500) -> list[MessageOut]:
        """The conversation's messages in order; at most the LAST `limit` of them."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute("select id from public.conversations where id = %s", (conversation_id,))
            if await cur.fetchone() is None:
                raise ConversationNotFoundError(str(conversation_id))
            cur = await conn.execute(
                """
                select * from (
                  select id, role, content, status, citations, model, cache_hit, feedback, metadata, created_at
                  from public.messages
                  where conversation_id = %s and role in ('user', 'assistant')
                  order by created_at desc, role asc
                  limit %s
                ) latest
                order by created_at, role desc
                """,
                (conversation_id, limit),
            )
            rows = await cur.fetchall()
        return [
            MessageOut(
                id=r["id"],
                role=r["role"],
                content=r["content"],
                status=r["status"],
                citations=[Citation.model_validate(c) for c in r["citations"] or []],
                model=r["model"],
                cache_hit=r["cache_hit"],
                feedback=r["feedback"],
                related=[Citation.model_validate(c) for c in (r["metadata"] or {}).get("related", [])],
                uncited=bool((r["metadata"] or {}).get("uncited", False)),
                agent=(r["metadata"] or {}).get("agent"),
                answer_language=(r["metadata"] or {}).get("answer_language"),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    async def delete_conversation(self, claims: Claims, conversation_id: UUID) -> bool:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute("delete from public.conversations where id = %s returning id", (conversation_id,))
            return await cur.fetchone() is not None

    async def save_feedback(
        self, claims: Claims, message_id: UUID, value: int, comment: str | None
    ) -> str | None | Literal[False]:
        """Returns the message's Langfuse trace id (None if it has none), or False if the
        message is not an assistant message of this user."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                """
                update public.messages set feedback = %s, feedback_comment = %s
                where id = %s and role = 'assistant'
                returning metadata ->> 'langfuse_trace_id' as trace_id
                """,
                (value, comment, message_id),
            )
            row = await cur.fetchone()
        if row is None:
            return False
        trace_id: str | None = row["trace_id"]
        return trace_id


def history_limit(turns: int) -> int:
    return max(0, turns) * 2


def citations_json(citations: Sequence[Citation]) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json") for c in citations]
