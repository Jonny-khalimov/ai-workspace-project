"""Hybrid search (shared core): keyword + vector retrieval, RRF fusion, LLM reranking.

    query -> 1. understand (normalize, 제N조, rewrite)  -> 2. retrieve (keyword ‖ vector, in SQL)
          -> 3. fuse (RRF + article boost + dedup)    -> 4. rerank (LLM)  -> top_k results

Security: every query runs AS THE USER (RLS) and ALSO filters by the allowed team_ids inside
the SQL. RLS is the safety net (a bug here still cannot leak another company's data); the
team filter makes "search only team X" exact, and lets the vector index filter early.
Feature 2: private documents ("My documents", owner_id set) are NEVER part of team search. They
are searched only when the user asks for it (include_private) or names the document itself.

Every LLM step can fail without failing the search (graceful degradation):
rewrite fails -> original query; embedding fails -> keyword only; rerank fails -> fused order.
"""

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.config import Settings
from core.db import DbConnection, DbPool, user_connection
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.retrieval.cache import LRUCache
from core.retrieval.embedding import to_pgvector
from core.retrieval.fusion import Candidate, diversify, fuse
from core.retrieval.meeting import MeetingRef
from core.retrieval.query import (
    HistoryMessage,
    QueryRefs,
    RewriteKey,
    RewriteOutcome,
    RewriteStatus,
    find_refs,
    keyword_terms,
    normalize_query,
    rewrite_query,
    should_rewrite,
)
from core.retrieval.rerank import RerankOutcome, rerank, rerank_order

logger = logging.getLogger(__name__)

type SearchMode = Literal["hybrid", "keyword", "vector"]
type VectorScan = Literal["iterative_scan", "ef_search"]

# hnsw.ef_search used when iterative scans are not available (pgvector < 0.8). Default is 40.
FALLBACK_EF_SEARCH = 200


# --- configuration and per-request options ------------------------------------------


@dataclass(frozen=True)
class SearchConfig:
    keyword_weight: float = 1.0
    vector_weight: float = 1.0
    rrf_k: int = 60
    candidates_per_retriever: int = 20
    rerank_candidates: int = 15
    max_chunks_per_doc: int = 3
    article_boost: float = 0.05
    relevance_threshold: float = 4.0
    specific_query_chars: int = 40
    rewrite_timeout_s: float = 8.0
    rerank_timeout_s: float = 20.0
    rerank_snippet_chars: int = 300

    @classmethod
    def from_settings(cls, s: Settings) -> "SearchConfig":
        return cls(
            keyword_weight=s.search_keyword_weight,
            vector_weight=s.search_vector_weight,
            rrf_k=s.search_rrf_k,
            candidates_per_retriever=s.search_candidates_per_retriever,
            rerank_candidates=s.search_rerank_candidates,
            max_chunks_per_doc=s.search_max_chunks_per_doc,
            article_boost=s.search_article_boost,
            relevance_threshold=s.search_relevance_threshold,
            specific_query_chars=s.search_specific_query_chars,
            rewrite_timeout_s=s.search_rewrite_timeout_s,
            rerank_timeout_s=s.search_rerank_timeout_s,
            rerank_snippet_chars=s.search_rerank_snippet_chars,
        )


class SearchOptions(BaseModel):
    rewrite: bool | None = None  # None = automatic (skipped for specific queries without history)
    rerank: bool = True
    mode: SearchMode = "hybrid"  # keyword / vector only: for evaluation and debugging
    debug: bool = False  # include the candidates before reranking and other internals
    include_private: bool = False  # Feature 2: also search the user's OWN private documents


class SearchState:
    """What lives as long as the process: caches and the detected pgvector feature."""

    def __init__(self, cache_size: int = 512) -> None:
        self.rewrites: LRUCache[RewriteKey, RewriteOutcome] = LRUCache(cache_size)
        self.embeddings: LRUCache[tuple[str, str], list[float]] = LRUCache(cache_size)
        self.vector_scan: VectorScan | None = None


# --- response shapes ------------------------------------------------------------------


class SearchScores(BaseModel):
    keyword_rank: int | None = None
    keyword_score: float | None = None
    vector_rank: int | None = None
    vector_similarity: float | None = None
    rrf: float = 0.0
    article_boost: bool = False
    rerank: float | None = None
    rerank_reason: str | None = None


class SearchResult(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    chunk_type: str
    chunk_index: int
    content: str
    matched_terms: list[str]  # query terms found in this chunk (for highlighting)
    scores: SearchScores
    injection_flagged: bool = False  # Step 11: shown with a ⚠️ and wrapped with a warning in prompts
    injection_scanned: bool = True
    meeting: MeetingRef | None = None


class SearchModels(BaseModel):
    rewrite: str | None = None
    embedding: str | None = None
    rerank: str | None = None


class SearchDebug(BaseModel):
    keyword_terms: list[str]
    article_refs: list[str]
    addenda: bool
    vector_scan: VectorScan | None
    keyword_hits: int
    vector_hits: int
    rewrite_error: str | None = None
    rerank: dict[str, Any] = Field(default_factory=dict)
    candidates: list[SearchResult] = Field(default_factory=list)  # fused, before reranking


class SearchResponse(BaseModel):
    query: str
    standalone_query: str
    keywords: list[str]
    expanded_terms: list[str]
    rewrite_status: RewriteStatus
    mode: SearchMode
    reranked: bool
    # False = the best rerank score is below the threshold: Step 8 answers "문서에서 찾을 수 없습니다".
    has_relevant_results: bool
    results: list[SearchResult]
    timings_ms: dict[str, int]
    models: SearchModels
    warnings: list[str]
    debug: SearchDebug | None = None


@dataclass(frozen=True)
class QueryUnderstanding:
    standalone_query: str
    rewrite_status: RewriteStatus
    vector: list[float] | None  # None = embedding failed
    embedding_model: str | None


# --- SQL --------------------------------------------------------------------------------

_COLUMNS = """
    c.id, c.document_id, d.title, c.heading_path, c.chunk_index, c.chunk_type, c.content,
    c.page_start, c.page_end, c.content_morphs,
    coalesce((c.metadata->>'injection_flagged')::boolean, false) as injection_flagged,
    coalesce(c.metadata->>'injection_scan', 'pending') = 'done' as injection_scanned,
    case when c.metadata ? 'meeting_id' then c.metadata end as meeting
"""


def _doc_filter(document_ids: Sequence[UUID] | None) -> str:
    # A fixed SQL fragment chosen by code, never built from user text; the ids are parameters.
    return "and c.document_id = any(%(document_ids)s::uuid[])" if document_ids else ""


# Which chunks a search may see: team chunks of the allowed teams, plus (only when asked) the
# user's own private chunks. `c.owner_id = auth.uid()` is checked here too, not only by RLS.
_SCOPE = (
    "((c.owner_id is null and c.team_id = any(%(team_ids)s::uuid[])) "
    "or (%(include_private)s and c.owner_id = auth.uid()))"
)


async def keyword_search(
    conn: DbConnection, terms: Sequence[str], team_ids: Sequence[UUID], document_ids: Sequence[UUID] | None, limit: int,
    include_private: bool = False,
) -> list[Candidate]:
    """Full-text search over the Kiwi terms, ranked by ts_rank_cd.

    The terms go in as ONE array parameter; Postgres itself quotes each one (quote_literal)
    and joins them with | (OR) into the tsquery. User text is never formatted into SQL, and
    terms were already stripped of tsquery operators (& | ! : ( ) ') by `safe_term`.
    """
    if not terms:
        return []
    cur = await conn.execute(
        f"""
        with q as (
            select to_tsquery('simple', array_to_string(
                array(select quote_literal(t) from unnest(%(terms)s::text[]) as t), ' | ')) as query
        )
        select {_COLUMNS}, ts_rank_cd(c.tsv, q.query) as score
        from q, public.chunks c
        join public.documents d on d.id = c.document_id
        where {_SCOPE} and d.status = 'ready' and c.tsv @@ q.query
              {_doc_filter(document_ids)}
        order by score desc, c.chunk_index, c.id
        limit %(limit)s
        """,
        {"terms": list(terms), "team_ids": list(team_ids), "document_ids": list(document_ids or []), "limit": limit,
         "include_private": include_private},
    )
    candidates = []
    for rank, row in enumerate(await cur.fetchall(), start=1):
        c = Candidate.from_row(row)
        c.keyword_rank, c.keyword_score = rank, round(float(row["score"]), 4)
        candidates.append(c)
    return candidates


async def configure_vector_scan(conn: DbConnection, scan: VectorScan) -> None:
    """Make FILTERED HNSW searches return enough rows (settings end with the transaction).

    An HNSW index scan looks at ef_search (default 40) nearest vectors, and only THEN the
    team filter runs. If those 40 belong to other teams, a plain scan returns 0 rows even
    though this team has chunks. pgvector >= 0.8 can keep scanning until enough rows pass
    the filter (iterative scan). Older versions: look at more vectors (bigger ef_search).
    """
    if scan == "iterative_scan":
        # relaxed_order is faster than strict_order; the outer query re-sorts exactly.
        await conn.execute("select set_config('hnsw.iterative_scan', 'relaxed_order', true)")
    else:
        await conn.execute("select set_config('hnsw.ef_search', %s, true)", (str(FALLBACK_EF_SEARCH),))


async def vector_search(
    conn: DbConnection,
    vector: Sequence[float],
    team_ids: Sequence[UUID],
    document_ids: Sequence[UUID] | None,
    limit: int,
    scan: VectorScan,
    include_private: bool = False,
) -> list[Candidate]:
    """Nearest chunks by cosine distance, with the team filter INSIDE the query (pre-filter)."""
    await configure_vector_scan(conn, scan)
    cur = await conn.execute(
        f"""
        with nearest as materialized (
            select c.id, c.embedding <=> %(vector)s::extensions.vector as distance
            from public.chunks c
            where {_SCOPE} and c.embedding is not null
                  {_doc_filter(document_ids)}
            order by c.embedding <=> %(vector)s::extensions.vector
            limit %(limit)s
        )
        select {_COLUMNS}, 1 - n.distance as similarity
        from nearest n
        join public.chunks c on c.id = n.id
        join public.documents d on d.id = c.document_id
        where d.status = 'ready'
        order by n.distance, c.id
        """,
        {"vector": to_pgvector(vector), "team_ids": list(team_ids),
         "document_ids": list(document_ids or []), "limit": limit, "include_private": include_private},
    )
    candidates = []
    for rank, row in enumerate(await cur.fetchall(), start=1):
        c = Candidate.from_row(row)
        c.vector_rank, c.vector_similarity = rank, round(float(row["similarity"]), 4)
        candidates.append(c)
    return candidates


async def detect_vector_scan(conn: DbConnection) -> VectorScan:
    """pgvector 0.8.0 added hnsw.iterative_scan."""
    cur = await conn.execute("select extversion from pg_extension where extname = 'vector'")
    row = await cur.fetchone()
    version = tuple(int(p) for p in re.findall(r"\d+", row["extversion"])[:3]) if row else (0,)
    return "iterative_scan" if version >= (0, 8, 0) else "ef_search"


# --- helpers ------------------------------------------------------------------------------


def matched_terms(terms: Sequence[str], candidate: Candidate) -> list[str]:
    """Query terms that are in this chunk's index AND visible in its text (for highlighting).
    One-syllable stems like 받 are left out: highlighting them would mark half the text."""
    indexed = set(candidate.content_morphs.split())
    text = candidate.content.lower()
    return [t for t in terms if t in indexed and t in text and (len(t) >= 2 or t.isdigit())]


def _result(c: Candidate, terms: Sequence[str]) -> SearchResult:
    return SearchResult(
        chunk_id=c.chunk_id,
        document_id=c.document_id,
        document_title=c.document_title,
        heading_path=c.heading_path,
        page_start=c.page_start,
        page_end=c.page_end,
        chunk_type=c.chunk_type,
        chunk_index=c.chunk_index,
        content=c.content,
        matched_terms=matched_terms(terms, c),
        injection_flagged=c.injection_flagged,
        injection_scanned=c.injection_scanned,
        meeting=c.meeting,
        scores=SearchScores(
            keyword_rank=c.keyword_rank,
            keyword_score=c.keyword_score,
            vector_rank=c.vector_rank,
            vector_similarity=c.vector_similarity,
            rrf=round(c.rrf, 5),
            article_boost=c.boosted,
            rerank=c.rerank,
            rerank_reason=c.rerank_reason,
        ),
    )


class _Timer:
    def __init__(self) -> None:
        self.timings: dict[str, int] = {}

    def track(self, name: str, started: float) -> None:
        self.timings[name] = int((time.perf_counter() - started) * 1000)


def _error_text(err: Exception) -> str:
    return f"{type(err).__name__}: {str(err)[:200]}" if str(err) else type(err).__name__


# --- the searcher ---------------------------------------------------------------------------


class HybridSearcher:
    def __init__(self, pool: DbPool, gateway: LLMGateway, config: SearchConfig, state: SearchState) -> None:
        self.pool = pool
        self.gateway = gateway
        self.config = config
        self.state = state

    async def search(
        self,
        query: str,
        claims: dict[str, Any],
        team_ids: Sequence[UUID],
        document_ids: Sequence[UUID] | None = None,
        history: Sequence[HistoryMessage] | None = None,
        top_k: int = 5,
        options: SearchOptions | None = None,
    ) -> SearchResponse:
        """`claims` = the user's verified JWT claims (queries run as this user, RLS applies).
        `team_ids` must already be checked to be teams the user belongs to (the API does it)."""
        options = options or SearchOptions()
        history = list(history or [])
        cfg, tracer = self.config, self.gateway.tracer
        timer, warnings = _Timer(), []
        started = time.perf_counter()
        if not team_ids:
            raise ValueError("team_ids must not be empty")

        with tracer.stage("search") as root:
            # ---- Stage 1: query understanding
            t = time.perf_counter()
            with tracer.stage("search.rewrite") as span:
                query = normalize_query(query)
                refs = find_refs(query)
                rewrite = await self._rewrite(query, refs, history, options)
                if rewrite.status == "failed":
                    warnings.append("Query rewriting failed, so the original query was used.")
                standalone = rewrite.standalone_query
                refs = find_refs(standalone) if not refs.refs else refs  # follow-ups may gain a 제N조
                terms = await asyncio.to_thread(
                    keyword_terms, [standalone, *rewrite.keywords, *rewrite.expanded_terms]
                )
                span.update(status=rewrite.status, model=rewrite.model, history_messages=len(history),
                            keyword_terms=len(terms), article_refs=[r.label for r in refs.refs])
            timer.track("rewrite", t)

            # ---- Stage 2: retrieval (keyword and vector run at the same time)
            use_keyword, use_vector = options.mode in ("hybrid", "keyword"), options.mode in ("hybrid", "vector")
            # A question about named documents may include the user's own private ones (RLS decides
            # what is visible); otherwise private documents only when the user asked for them.
            private = options.include_private or bool(document_ids)
            keyword_task = (
                self._keyword(terms, team_ids, document_ids, claims, timer, private) if use_keyword else _empty()
            )
            vector_task = (
                self._vector(standalone, team_ids, document_ids, claims, timer, warnings, private)
                if use_vector else _empty()
            )
            (keyword, _), (vector, embed_model) = await asyncio.gather(keyword_task, vector_task)

            # ---- Stage 3: fusion
            t = time.perf_counter()
            with tracer.stage("search.fusion") as span:
                candidates = fuse(
                    keyword,
                    vector,
                    refs=refs,
                    weights={"keyword": cfg.keyword_weight, "vector": cfg.vector_weight},
                    k=cfg.rrf_k,
                    article_boost=cfg.article_boost,
                    max_per_doc=cfg.max_chunks_per_doc,
                    limit=cfg.rerank_candidates,
                )
                span.update(keyword_hits=len(keyword), vector_hits=len(vector), candidates=len(candidates),
                            boosted=sum(c.boosted for c in candidates))
            timer.track("fusion", t)
            debug_candidates = [_result(c, terms) for c in candidates] if options.debug else []

            # ---- Stage 4: reranking
            outcome = RerankOutcome(ok=False)
            if options.rerank and candidates:
                t = time.perf_counter()
                with tracer.stage("search.rerank") as span:
                    outcome = await rerank(
                        standalone, candidates, self.gateway,
                        snippet_chars=cfg.rerank_snippet_chars, timeout_s=cfg.rerank_timeout_s,
                    )
                    span.update(ok=outcome.ok, model=outcome.model, scored=outcome.scored, sent=outcome.sent,
                                prompt_tokens=outcome.prompt_tokens, budget_tokens=outcome.budget_tokens)
                timer.track("rerank", t)
                if not outcome.ok:
                    warnings.append("Reranking failed, so results are in fused (RRF) order.")
            ordered = rerank_order(candidates) if outcome.ok else candidates
            final = diversify(ordered, cfg.max_chunks_per_doc, top_k)

            if outcome.ok:
                best = max((c.rerank for c in final if c.rerank is not None), default=0.0)
                relevant = best >= cfg.relevance_threshold
            else:
                relevant = bool(final)  # without a reranker we cannot judge: do not block
            timer.track("total", started)
            root.update(mode=options.mode, results=len(final), reranked=outcome.ok,
                        has_relevant_results=relevant, timings_ms=timer.timings, warnings=len(warnings))

        return SearchResponse(
            query=query,
            standalone_query=standalone,
            keywords=rewrite.keywords,
            expanded_terms=rewrite.expanded_terms,
            rewrite_status=rewrite.status,
            mode=options.mode,
            reranked=outcome.ok,
            has_relevant_results=relevant,
            results=[_result(c, terms) for c in final],
            timings_ms=timer.timings,
            models=SearchModels(rewrite=rewrite.model, embedding=embed_model, rerank=outcome.model),
            warnings=warnings,
            debug=SearchDebug(
                keyword_terms=terms,
                article_refs=[r.label for r in refs.refs],
                addenda=refs.addenda,
                vector_scan=self.state.vector_scan,
                keyword_hits=len(keyword),
                vector_hits=len(vector),
                rewrite_error=rewrite.error,
                rerank={"error": outcome.error, "sent": outcome.sent, "scored": outcome.scored,
                        "prompt_tokens": outcome.prompt_tokens, "budget_tokens": outcome.budget_tokens,
                        "snippet_chars": outcome.snippet_chars},
                candidates=debug_candidates,
            )
            if options.debug
            else None,
        )

    async def understand(self, query: str, history: Sequence[HistoryMessage] | None = None) -> QueryUnderstanding:
        """Stage 1 only + the query embedding: what the semantic answer cache needs BEFORE
        searching. Both results land in this searcher's caches, so a `search()` right after
        makes no extra rewrite or embedding call."""
        query = normalize_query(query)
        rewrite = await self._rewrite(query, find_refs(query), list(history or []), SearchOptions())
        try:
            vector, model, _ = await self._embed_query(rewrite.standalone_query)
        except LLMError as err:
            logger.warning("understand_embed_failed (%s)", _error_text(err))
            vector, model = None, None
        return QueryUnderstanding(rewrite.standalone_query, rewrite.status, vector, model)

    # ---- stages ----------------------------------------------------------------------

    async def _rewrite(
        self, query: str, refs: QueryRefs, history: Sequence[HistoryMessage], options: SearchOptions
    ) -> RewriteOutcome:
        wanted = options.rewrite if options.rewrite is not None else should_rewrite(
            query, refs, history, self.config.specific_query_chars
        )
        if not wanted:
            status: RewriteStatus = "disabled" if options.rewrite is False else "skipped_specific"
            return RewriteOutcome(query, [], [], status=status)
        return await rewrite_query(
            query, history, self.gateway, self.state.rewrites, timeout_s=self.config.rewrite_timeout_s
        )

    async def _keyword(
        self, terms: Sequence[str], team_ids: Sequence[UUID], document_ids: Sequence[UUID] | None,
        claims: dict[str, Any], timer: _Timer, include_private: bool = False,
    ) -> tuple[list[Candidate], None]:
        t = time.perf_counter()
        with self.gateway.tracer.stage("search.keyword") as span:
            async with user_connection(self.pool, claims) as conn:
                found = await keyword_search(
                    conn, terms, team_ids, document_ids, self.config.candidates_per_retriever, include_private
                )
            span.update(terms=len(terms), hits=len(found))
        timer.track("keyword", t)
        return found, None

    async def _vector(
        self, query: str, team_ids: Sequence[UUID], document_ids: Sequence[UUID] | None,
        claims: dict[str, Any], timer: _Timer, warnings: list[str], include_private: bool = False,
    ) -> tuple[list[Candidate], str | None]:
        t = time.perf_counter()
        with self.gateway.tracer.stage("search.vector") as span:
            try:
                vector, model, cached = await self._embed_query(query)
            except LLMError as err:
                logger.warning("search_embed_failed keyword results only (%s)", _error_text(err))
                warnings.append("The query could not be embedded, so only keyword search was used.")
                span.update(error=type(err).__name__)
                timer.track("vector", t)
                return [], None
            timer.track("embed", t)
            async with user_connection(self.pool, claims) as conn:
                if self.state.vector_scan is None:
                    self.state.vector_scan = await detect_vector_scan(conn)
                found = await vector_search(
                    conn, vector, team_ids, document_ids, self.config.candidates_per_retriever, self.state.vector_scan,
                    include_private,
                )
            span.update(model=model, embedding_cached=cached, hits=len(found), scan=self.state.vector_scan)
        timer.track("vector", t)
        return found, model

    async def _embed_query(self, query: str) -> tuple[list[float], str, bool]:
        model = self.gateway.embedding.model if self.gateway.embedding else ""
        key = (model, query)
        cached = self.state.embeddings.get(key)
        if cached is not None:
            return cached, model, True
        result = await self.gateway.embed([query], task="query")
        self.state.embeddings.put(key, result.vectors[0])
        return result.vectors[0], result.model, False


async def _empty() -> tuple[list[Candidate], None]:
    return [], None
