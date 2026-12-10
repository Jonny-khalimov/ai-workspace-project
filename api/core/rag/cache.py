"""Semantic answer cache (shared core).

Key   = embedding of the STANDALONE query (after the search rewrite, so "그럼 3년이면요?"
        and "3년 근무하면 연차 며칠?" can share an entry) + the scope: the EXACT set of team
        ids AND the exact set of documents the question was limited to (none = whole teams)
        AND the answer language (Feature 2: a Korean answer is never served to someone who
        wants English, even for the same question).
Hit   = same scope AND same embedding model AND cosine similarity >= threshold (0.95)
        AND not expired AND every cited document is unchanged (same updated_at).
Store = only complete answers with valid citations that came from relevant search results.

The decision logic lives in `SemanticCache`; storage is a small backend interface, so the
logic is tested offline with an in-memory backend and runs on Postgres in the app.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbPool, user_connection
from core.rag.citations import Citation
from core.retrieval.embedding import to_pgvector

logger = logging.getLogger(__name__)

type Claims = dict[str, Any]


def team_scope(team_ids: Sequence[UUID]) -> str:
    """Order-independent key for a set of teams: {B, A} and {A, B} are the same scope."""
    return ",".join(sorted({str(t) for t in team_ids}))


def cache_scope(
    team_ids: Sequence[UUID], document_ids: Sequence[UUID] | None = None, language: str | None = None
) -> str:
    """The full lookup key: teams AND documents AND answer language. "docs:*" = not limited to
    documents, so an answer about ONE document and an answer over the whole team never share an
    entry; "lang:en" and "lang:ko" never share one either."""
    docs = ",".join(sorted({str(d) for d in document_ids})) if document_ids else "*"
    scope = f"teams:{team_scope(team_ids)}|docs:{docs}"
    return f"{scope}|lang:{language}" if language else scope


def should_cache(*, status: str, has_relevant_results: bool, uncited: bool, cache_hit: bool) -> bool:
    """Never cache "not found", stopped or failed answers, answers without valid citations,
    or answers that came from the cache themselves."""
    return status == "complete" and has_relevant_results and not uncited and not cache_hit


@dataclass(frozen=True)
class CacheEntry:
    id: UUID
    question: str
    standalone_query: str
    answer: str
    citations: list[Citation]
    team_ids: list[UUID]
    document_versions: dict[UUID, datetime]  # cited document -> its updated_at when answered
    model: str | None
    created_at: datetime
    expires_at: datetime
    hit_count: int = 0
    document_ids: list[UUID] = field(default_factory=list)  # the question's document scope


@dataclass(frozen=True)
class NewCacheEntry:
    question: str
    standalone_query: str
    embedding: list[float]
    embedding_model: str
    answer: str
    citations: list[Citation]
    team_ids: list[UUID]
    document_versions: dict[UUID, datetime]
    model: str | None
    expires_at: datetime
    document_ids: list[UUID] = field(default_factory=list)
    language: str | None = None  # the answer language, part of the scope


@dataclass(frozen=True)
class CacheMatch:
    entry: CacheEntry
    similarity: float


@dataclass(frozen=True)
class CacheHit:
    entry: CacheEntry
    similarity: float


@dataclass
class LookupReport:
    """Why the lookup ended the way it did (saved in message metadata)."""

    hit: bool = False
    similarity: float | None = None  # best similarity seen in this scope
    removed: list[str] = field(default_factory=list)  # "expired" / "document_changed"


class CacheBackend(Protocol):
    async def nearest(
        self, claims: Claims, vector: Sequence[float], scope: str, embedding_model: str, limit: int
    ) -> list[CacheMatch]:
        """Most similar entries in this exact scope, best first (expired ones included)."""
        ...

    async def document_versions(self, claims: Claims, document_ids: Sequence[UUID]) -> dict[UUID, datetime]:
        """Current updated_at of each document the user can see (missing = deleted / no access)."""
        ...

    async def delete(self, claims: Claims, entry_id: UUID) -> None: ...

    async def record_hit(self, claims: Claims, entry_id: UUID) -> None: ...

    async def insert(self, claims: Claims, entry: NewCacheEntry) -> UUID: ...


def is_fresh(entry: CacheEntry, current_versions: dict[UUID, datetime]) -> bool:
    """False if any cited document was changed, reprocessed or deleted since the answer."""
    return all(current_versions.get(doc_id) == version for doc_id, version in entry.document_versions.items())


class SemanticCache:
    def __init__(
        self,
        backend: CacheBackend,
        *,
        threshold: float = 0.95,
        ttl: timedelta = timedelta(days=7),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.backend = backend
        self.threshold = threshold
        self.ttl = ttl
        self._now = now

    async def lookup(
        self,
        claims: Claims,
        vector: Sequence[float],
        team_ids: Sequence[UUID],
        embedding_model: str,
        document_ids: Sequence[UUID] | None = None,
        language: str | None = None,
    ) -> tuple[CacheHit | None, LookupReport]:
        report = LookupReport()
        scope = cache_scope(team_ids, document_ids, language)
        matches = await self.backend.nearest(claims, vector, scope, embedding_model, limit=3)
        if matches:
            report.similarity = round(matches[0].similarity, 4)
        for match in matches:
            if match.similarity < self.threshold:
                break  # best first: the rest are even less similar
            entry = match.entry
            if entry.expires_at <= self._now():
                await self.backend.delete(claims, entry.id)
                report.removed.append("expired")
                continue
            versions = await self.backend.document_versions(claims, list(entry.document_versions))
            if not is_fresh(entry, versions):
                await self.backend.delete(claims, entry.id)
                report.removed.append("document_changed")
                continue
            await self.backend.record_hit(claims, entry.id)
            report.hit = True
            logger.info("answer_cache_hit similarity=%.4f entry=%s", match.similarity, entry.id)
            return CacheHit(entry=entry, similarity=match.similarity), report
        return None, report

    async def store(
        self,
        claims: Claims,
        *,
        question: str,
        standalone_query: str,
        embedding: list[float],
        embedding_model: str,
        answer: str,
        citations: list[Citation],
        team_ids: Sequence[UUID],
        document_versions: dict[UUID, datetime],
        model: str | None,
        document_ids: Sequence[UUID] | None = None,
        replace: bool = False,
        language: str | None = None,
    ) -> UUID | None:
        """Save a good answer. replace=True (the user pressed "regenerate") first deletes the
        entries that would have matched this question, so the old answer is not served again."""
        cited = {c.document_id for c in citations}
        versions = {doc: v for doc, v in document_versions.items() if doc in cited}
        if not citations or cited - versions.keys():
            return None  # we must know the version of every cited document to invalidate later
        if replace:
            scope = cache_scope(team_ids, document_ids, language)
            for match in await self.backend.nearest(claims, embedding, scope, embedding_model, limit=10):
                if match.similarity >= self.threshold:
                    await self.backend.delete(claims, match.entry.id)
        entry = NewCacheEntry(
            question=question,
            standalone_query=standalone_query,
            embedding=embedding,
            embedding_model=embedding_model,
            answer=answer,
            citations=citations,
            team_ids=sorted(set(team_ids), key=str),
            document_versions=versions,
            model=model,
            expires_at=self._now() + self.ttl,
            document_ids=sorted(set(document_ids or []), key=str),
            language=language,
        )
        return await self.backend.insert(claims, entry)


# --- Postgres backend -----------------------------------------------------------------------


def _entry(row: dict[str, Any]) -> CacheEntry:
    return CacheEntry(
        id=row["id"],
        question=row["question"],
        standalone_query=row["standalone_query"] or row["question"],
        answer=row["answer"],
        citations=[Citation.model_validate(c) for c in row["citations"] or []],
        team_ids=list(row["team_ids"]),
        document_versions={UUID(k): datetime.fromisoformat(v) for k, v in (row["document_versions"] or {}).items()},
        model=row["model"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        hit_count=row["hit_count"],
        document_ids=list(row["document_ids"] or []),
    )


class PgCacheBackend:
    """answer_cache in Postgres. Every query runs AS THE USER: RLS only shows entries whose
    teams are ALL teams of this user, so another team's cached answer can never come back."""

    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    async def nearest(
        self, claims: Claims, vector: Sequence[float], scope: str, embedding_model: str, limit: int
    ) -> list[CacheMatch]:
        # Exact similarity over this scope's entries (filtered by the scope index).
        # Ordering by `1 - distance` (not by `embedding <=> q`) keeps the HNSW index out on
        # purpose: a filtered HNSW scan can miss rows, an exact scan over one scope cannot.
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                """
                select *, 1 - (embedding <=> %(vector)s::extensions.vector) as similarity
                from public.answer_cache
                where scope = %(scope)s and embedding_model = %(model)s
                order by similarity desc
                limit %(limit)s
                """,
                {"vector": to_pgvector(vector), "scope": scope, "model": embedding_model, "limit": limit},
            )
            rows = await cur.fetchall()
        return [CacheMatch(_entry(r), float(r["similarity"])) for r in rows]

    async def document_versions(self, claims: Claims, document_ids: Sequence[UUID]) -> dict[UUID, datetime]:
        if not document_ids:
            return {}
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select id, updated_at from public.documents where id = any(%s::uuid[]) and status = 'ready'",
                (list(document_ids),),
            )
            return {r["id"]: r["updated_at"] for r in await cur.fetchall()}

    async def delete(self, claims: Claims, entry_id: UUID) -> None:
        async with user_connection(self.pool, claims) as conn:
            await conn.execute("delete from public.answer_cache where id = %s", (entry_id,))

    async def record_hit(self, claims: Claims, entry_id: UUID) -> None:
        async with user_connection(self.pool, claims) as conn:
            await conn.execute(
                "update public.answer_cache set hit_count = hit_count + 1, last_hit_at = now() where id = %s",
                (entry_id,),
            )

    async def insert(self, claims: Claims, entry: NewCacheEntry) -> UUID:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                """
                insert into public.answer_cache
                    (org_id, team_ids, scope, document_ids, question, standalone_query, embedding,
                     embedding_model, answer, citations, cited_document_ids, document_versions, model, expires_at)
                values (public.current_org_id(), %s, %s, %s, %s, %s, %s::extensions.vector,
                        %s, %s, %s, %s, %s, %s, %s)
                returning id
                """,
                (
                    entry.team_ids,
                    cache_scope(entry.team_ids, entry.document_ids, entry.language),
                    entry.document_ids,
                    entry.question,
                    entry.standalone_query,
                    to_pgvector(entry.embedding),
                    entry.embedding_model,
                    entry.answer,
                    Jsonb([c.model_dump(mode="json") for c in entry.citations]),
                    list(entry.document_versions),
                    Jsonb({str(k): v.isoformat() for k, v in entry.document_versions.items()}),
                    entry.model,
                    entry.expires_at,
                ),
            )
            row = await cur.fetchone()
        assert row is not None
        entry_id: UUID = row["id"]
        return entry_id
