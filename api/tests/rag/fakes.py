"""Offline fakes for the answer service: searcher, chat store, cache backend, answer model."""

import asyncio
import math
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from core.llm.base import LLMProvider
from core.llm.catalog import ModelSpec
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage, Completion
from core.rag.cache import CacheEntry, CacheMatch, NewCacheEntry, SemanticCache
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import AssistantRecord, ConversationNotFoundError
from core.retrieval.query import HistoryMessage
from core.retrieval.search import (
    QueryUnderstanding,
    SearchModels,
    SearchOptions,
    SearchResponse,
    SearchResult,
    SearchScores,
)
from tests.llm.fakes import FakeProvider, make_gateway, ref

DOC = uuid4()
# Like Groq's free tier: 8K tokens per minute -> answer budget 6,400 tokens.
ANSWER_SPEC = ModelSpec(max_context_tokens=131_072, supports_json=True, tokens_per_minute=8_000)


def result(heading: str, content: str, *, rerank: float = 8.0, doc: UUID = DOC) -> SearchResult:
    return SearchResult(
        chunk_id=uuid4(), document_id=doc, document_title="취업규칙",
        heading_path=["취업규칙", "제3장 휴가 및 경비", heading], page_start=3, page_end=3,
        chunk_type="text", chunk_index=0, content=content, matched_terms=[],
        scores=SearchScores(rrf=0.03, rerank=rerank),
    )


def response(results: list[SearchResult], *, relevant: bool = True, standalone: str = "연차는 며칠인가요?") -> SearchResponse:
    return SearchResponse(
        query=standalone, standalone_query=standalone, keywords=[], expanded_terms=[],
        rewrite_status="skipped_specific", mode="hybrid", reranked=True, has_relevant_results=relevant,
        results=results, timings_ms={"total": 5}, models=SearchModels(), warnings=[],
    )


def unit_vector(seed: int, dim: int = 8, tilt: float = 0.0) -> list[float]:
    """A unit vector; `tilt` rotates it a bit towards another axis (cosine = cos(tilt))."""
    v = [0.0] * dim
    v[seed % dim] = math.cos(tilt)
    v[(seed + 1) % dim] = math.sin(tilt)
    return v


class FakeSearcher:
    def __init__(self, search_response: SearchResponse, vector: list[float] | None = None) -> None:
        self.response = search_response
        self.vector = vector if vector is not None else unit_vector(0)
        self.searches = 0
        self.understood: list[tuple[str, list[HistoryMessage]]] = []
        self.document_scopes: list[list[UUID] | None] = []
        self.options: list[SearchOptions | None] = []

    async def understand(self, query: str, history: Sequence[HistoryMessage] | None = None) -> QueryUnderstanding:
        self.understood.append((query, list(history or [])))
        return QueryUnderstanding(self.response.standalone_query, "rewritten", self.vector, "fake-embed")

    async def search(self, query: str, claims: dict[str, Any], team_ids: Sequence[UUID],
                     document_ids: Sequence[UUID] | None = None, history: Sequence[HistoryMessage] | None = None,
                     top_k: int = 5, options: SearchOptions | None = None) -> SearchResponse:
        self.searches += 1
        self.document_scopes.append(list(document_ids) if document_ids else None)
        self.options.append(options)
        return self.response


class MemoryChatStore:
    def __init__(self) -> None:
        self.conversations: dict[UUID, list[tuple[str, Any]]] = {}
        self.assistant: list[AssistantRecord] = []
        self.titles: dict[UUID, str] = {}

    async def ensure_conversation(self, claims: dict[str, Any], conversation_id: UUID | None, title: str) -> tuple[UUID, bool]:
        if conversation_id is not None:
            if conversation_id not in self.conversations:
                raise ConversationNotFoundError(str(conversation_id))
            return conversation_id, False
        new_id = uuid4()
        self.conversations[new_id] = []
        return new_id, True

    async def load_history(self, claims: dict[str, Any], conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        msgs = [
            HistoryMessage(role="user", content=v) if role == "user" else HistoryMessage(role="assistant", content=v.content)
            for role, v in self.conversations[conversation_id]
            if role == "user" or v.status in ("complete", "not_found")
        ]
        return msgs[-max_messages:]

    async def add_user_message(self, claims: dict[str, Any], conversation_id: UUID, message_id: UUID, content: str) -> None:
        self.conversations[conversation_id].append(("user", content))

    async def add_assistant_message(self, claims: dict[str, Any], conversation_id: UUID, record: AssistantRecord) -> None:
        self.conversations[conversation_id].append(("assistant", record))
        self.assistant.append(record)

    async def delete_last_turn(self, claims: dict[str, Any], conversation_id: UUID) -> None:
        msgs = self.conversations[conversation_id]
        last_user = max((i for i, (role, _) in enumerate(msgs) if role == "user"), default=None)
        if last_user is not None:
            del msgs[last_user:]

    async def rename_conversation(self, claims: dict[str, Any], conversation_id: UUID, title: str) -> bool:
        self.titles[conversation_id] = title
        return conversation_id in self.conversations


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


class MemoryCacheBackend:
    """In-memory answer_cache. `visible_teams` imitates RLS: an entry is visible only if ALL
    its teams are teams of the caller (claims['teams'])."""

    def __init__(self) -> None:
        self.rows: dict[UUID, tuple[NewCacheEntry, CacheEntry]] = {}
        self.docs: dict[UUID, datetime] = {}  # document -> updated_at (missing = deleted)
        self.hits: list[UUID] = []

    def _visible(self, claims: dict[str, Any], entry: CacheEntry) -> bool:
        return set(entry.team_ids) <= set(claims.get("teams", entry.team_ids))

    async def nearest(self, claims: dict[str, Any], vector: Sequence[float], scope: str, embedding_model: str,
                      limit: int) -> list[CacheMatch]:
        from core.rag.cache import cache_scope

        matches = [
            CacheMatch(entry, _cosine(vector, new.embedding))
            for new, entry in self.rows.values()
            if cache_scope(new.team_ids, new.document_ids, new.language) == scope and new.embedding_model == embedding_model and self._visible(claims, entry)
        ]
        return sorted(matches, key=lambda m: -m.similarity)[:limit]

    async def document_versions(self, claims: dict[str, Any], document_ids: Sequence[UUID]) -> dict[UUID, datetime]:
        return {d: self.docs[d] for d in document_ids if d in self.docs}

    async def delete(self, claims: dict[str, Any], entry_id: UUID) -> None:
        self.rows.pop(entry_id, None)

    async def record_hit(self, claims: dict[str, Any], entry_id: UUID) -> None:
        self.hits.append(entry_id)

    async def insert(self, claims: dict[str, Any], entry: NewCacheEntry) -> UUID:
        entry_id = uuid4()
        self.rows[entry_id] = (entry, CacheEntry(
            id=entry_id, question=entry.question, standalone_query=entry.standalone_query, answer=entry.answer,
            citations=entry.citations, team_ids=entry.team_ids, document_versions=entry.document_versions,
            model=entry.model, created_at=datetime.now(UTC), expires_at=entry.expires_at,
            document_ids=entry.document_ids,
        ))
        return entry_id


class StoppableProvider(LLMProvider):
    """Streams `words`, then waits forever (until cancelled), like a long answer mid-way."""

    def __init__(self, words: list[str]) -> None:
        self.name = "fake"
        self.words = words
        self.started = asyncio.Event()

    async def stream(self, model: str, messages: Sequence[ChatMessage], **_: object) -> AsyncIterator[Completion]:  # type: ignore[override]
        for word in self.words:
            yield Completion(text=word)
        self.started.set()
        await asyncio.sleep(3600)
        yield Completion(tokens_in=1, tokens_out=1)


def answer_gateway(answer: str | LLMProvider = "연차휴가는 15일입니다 [1].") -> tuple[LLMGateway, LLMProvider]:
    provider = answer if isinstance(answer, LLMProvider) else FakeProvider("fake", {"answer-model": [answer]})
    gateway, _ = make_gateway({"fake": provider}, [ref("fake", "answer-model", ANSWER_SPEC)], real_time=True)
    return gateway, provider


def make_service(
    search_response: SearchResponse,
    *,
    answer: str | LLMProvider = "연차휴가는 15일입니다 [1].",
    cache_backend: MemoryCacheBackend | None = None,
    store: MemoryChatStore | None = None,
    searcher: FakeSearcher | None = None,
    threshold: float = 0.95,
) -> tuple[AnswerService, MemoryChatStore, LLMProvider]:
    gateway, provider = answer_gateway(answer)
    store = store or MemoryChatStore()
    cache = SemanticCache(cache_backend, threshold=threshold) if cache_backend is not None else None
    service = AnswerService(gateway, searcher or FakeSearcher(search_response), store, cache, AnswerConfig())
    return service, store, provider
