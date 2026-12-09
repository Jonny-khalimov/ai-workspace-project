"""Run ONE test item through search (retrieval mode) or the full answer service (answer mode)
and return a JSON-ready record. Metrics are computed later from these records, so a metric
can be fixed or added without spending quota again.
"""

import time
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from core.db import DbPool
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import AssistantRecord
from core.retrieval.query import HistoryMessage
from core.retrieval.search import HybridSearcher, SearchConfig, SearchOptions, SearchResponse, SearchState
from evals.cache import CallRecord, call_log
from evals.config import RunConfig, SearchSettings
from evals.judge import JudgeOutput, JudgeOutputError, build_messages, validate
from evals.metrics.answers import CitedSource, citation_pairs, is_refusal
from evals.metrics.retrieval import Retrieved, first_hit_rank, gold_ranks
from evals.schema import EvalItem
from evals.sections import gold_text

REWRITE = {"auto": None, "on": True, "off": False}
QUOTA_HINTS = ("daily free quota", "QuotaExhausted", "RateLimited", "429", "daily request cap", "quota")


class ItemError(Exception):
    def __init__(self, message: str, *, quota: bool = False) -> None:
        super().__init__(message)
        self.quota = quota


def looks_like_quota(text: str | None) -> bool:
    return bool(text) and any(h.lower() in (text or "").lower() for h in QUOTA_HINTS)


def search_config(s: SearchSettings) -> SearchConfig:
    return SearchConfig(
        candidates_per_retriever=s.candidates_per_retriever,
        rerank_candidates=s.rerank_candidates,
        max_chunks_per_doc=s.max_chunks_per_doc,
        relevance_threshold=s.relevance_threshold,
    )


def make_searcher(pool: DbPool, gateway: LLMGateway, s: SearchSettings) -> HybridSearcher:
    return HybridSearcher(pool, gateway, search_config(s), SearchState())


def _usage(calls: Sequence[CallRecord], wall_ms: int) -> dict[str, Any]:
    """Latency as on the FIRST run: wall time - time spent on calls now + their original latency."""
    elapsed = sum(c.elapsed_ms for c in calls)
    original = sum(c.latency_ms for c in calls)
    return {"latency_ms": max(0, wall_ms - elapsed + original), "wall_ms": wall_ms,
            "calls": [c.as_dict() for c in calls]}


def _chunk_json(r: Any) -> dict[str, Any]:
    return {"title": r.document_title, "heading_path": r.heading_path, "chunk_type": r.chunk_type,
            "rerank": r.scores.rerank, "rrf": r.scores.rrf, "chars": len(r.content)}


def check_search(response: SearchResponse, s: SearchSettings) -> None:
    """In the app a failed rewrite/rerank/embedding degrades gracefully. In an evaluation that
    would silently measure a DIFFERENT pipeline, so it is an item error instead."""
    debug = response.debug
    if s.rerank and response.results and not response.reranked:
        error = (debug.rerank.get("error") if debug else None) or "rerank failed"
        raise ItemError(f"rerank failed: {error}", quota=looks_like_quota(str(error)))
    if response.rewrite_status == "failed":
        error = debug.rewrite_error if debug else None
        raise ItemError(f"rewrite failed: {error}", quota=looks_like_quota(error))
    if s.mode != "keyword" and any("embedded" in w for w in response.warnings):
        raise ItemError("query embedding failed", quota=True)


async def run_retrieval(searcher: HybridSearcher, claims: dict[str, Any], team_id: UUID, item: EvalItem,
                        run: RunConfig) -> dict[str, Any]:
    s = run.search
    calls: list[CallRecord] = []
    token = call_log.set(calls)
    started = time.perf_counter()
    try:
        response = await searcher.search(
            item.question, claims, [team_id], history=item.history, top_k=s.top_k,
            options=SearchOptions(mode=s.mode, rerank=s.rerank, rewrite=REWRITE[s.rewrite], debug=True),
        )
    except LLMError as err:
        raise ItemError(f"{type(err).__name__}: {err}", quota=looks_like_quota(str(err))) from err
    finally:
        call_log.reset(token)
    check_search(response, s)
    wall_ms = int((time.perf_counter() - started) * 1000)
    results = [Retrieved(r.document_title, r.heading_path) for r in response.results]
    candidates = [Retrieved(r.document_title, r.heading_path) for r in (response.debug.candidates if response.debug else [])]
    ranks = gold_ranks(results, item.gold_sources)
    scores = [r.scores.rerank for r in response.results if r.scores.rerank is not None]
    return {
        "standalone_query": response.standalone_query,
        "rewrite_status": response.rewrite_status,
        "reranked": response.reranked,
        "has_relevant_results": response.has_relevant_results,
        "best_rerank": max(scores) if scores else None,
        "results": [_chunk_json(r) for r in response.results],
        "gold_ranks": ranks,
        "first_hit_rank": first_hit_rank(ranks),
        "candidate_gold_ranks": gold_ranks(candidates, item.gold_sources),  # in the fused list, before reranking
        "models": response.models.model_dump(),
        **_usage(calls, wall_ms),
    }


class EvalStore:
    """Conversations in memory: each item gets a conversation holding exactly its preset history."""

    def __init__(self) -> None:
        self.history: dict[UUID, list[HistoryMessage]] = {}

    async def ensure_conversation(self, claims: dict[str, Any], conversation_id: UUID | None, title: str) -> tuple[UUID, bool]:
        if conversation_id is None or conversation_id not in self.history:
            conversation_id = conversation_id or uuid4()
            self.history.setdefault(conversation_id, [])
            return conversation_id, not self.history[conversation_id]
        return conversation_id, False

    async def load_history(self, claims: dict[str, Any], conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        return self.history.get(conversation_id, [])[-max_messages:]

    async def add_user_message(self, claims: dict[str, Any], conversation_id: UUID, message_id: UUID, content: str) -> None:
        return None

    async def add_assistant_message(self, claims: dict[str, Any], conversation_id: UUID, record: AssistantRecord) -> None:
        return None

    async def delete_last_turn(self, claims: dict[str, Any], conversation_id: UUID) -> None:
        return None

    async def rename_conversation(self, claims: dict[str, Any], conversation_id: UUID, title: str) -> bool:
        return True


async def _chunk_contents(pool: DbPool, chunk_ids: Sequence[str]) -> dict[str, str]:
    if not chunk_ids:
        return {}
    async with pool.connection() as conn:
        cur = await conn.execute("select id::text as id, content from public.chunks where id = any(%s::uuid[])",
                                 (list(chunk_ids),))
        return {r["id"]: r["content"] for r in await cur.fetchall()}


async def run_answer(service: AnswerService, store: EvalStore, pool: DbPool, claims: dict[str, Any], team_id: UUID,
                     item: EvalItem) -> dict[str, Any]:
    calls: list[CallRecord] = []
    token = call_log.set(calls)
    started = time.perf_counter()
    conversation_id = uuid4()
    store.history[conversation_id] = list(item.history)
    content, citations, sources, done, error = "", [], [], {}, None
    try:
        async for event in service.answer(item.question, claims, [team_id], conversation_id=conversation_id):
            if event.event == "sources":
                sources = event.data["sources"]
            elif event.event == "citations":
                content, citations = event.data["content"], event.data["citations"]
            elif event.event == "done":
                done = event.data
            elif event.event == "error":
                error = event.data.get("message")
    finally:
        call_log.reset(token)
    if error:
        # The service shows only a friendly message; "busy" means every model was skipped or failed.
        raise ItemError(f"answer error: {error}", quota="바쁩니다" in error)
    wall_ms = int((time.perf_counter() - started) * 1000)
    texts = await _chunk_contents(pool, [c["chunk_id"] for c in citations])
    return {
        "answer": content,
        "status": done.get("status"),
        "refused": is_refusal(done.get("status"), content),
        "uncited": done.get("uncited"),
        "model": done.get("model"),
        "provider": done.get("provider"),
        "citations": [{"n": c["n"], "title": c["document_title"], "heading_path": c["heading_path"],
                       "content": texts.get(c["chunk_id"], c.get("snippet", ""))} for c in citations],
        "sources": [{"n": s["n"], "title": s["document_title"], "heading_path": s["heading_path"]} for s in sources],
        "source_kind": "related" if done.get("status") == "not_found" else "sources",
        **_usage(calls, wall_ms),
    }


async def judge_answer(gateway: LLMGateway, item: EvalItem, record: dict[str, Any]) -> dict[str, Any]:
    """LLM judge on one answer (cached like every call). Deterministic shortcuts first:
    a refusal needs no judge (correct for no-answer items, wrong for answerable ones)."""
    if record["refused"]:
        return {"correctness": 0.0 if item.answerable else 1.0, "faithfulness": None, "citation_supported": [],
                "reason": "refusal (no judge call)", "unsupported_claims": [], "judge_model": None}
    cited = [CitedSource(c["n"], c["title"], c["heading_path"], c["content"]) for c in record["citations"]]
    pairs = citation_pairs(record["answer"])
    messages = build_messages(
        question=item.question,
        history=[(m.role, m.content) for m in item.history],
        reference_facts=item.key_facts,
        reference_text=gold_text(item.gold_sources),
        answer=record["answer"],
        sources=cited,
        pairs=pairs,
        judge_note=item.judge_note,
    )
    calls: list[CallRecord] = []
    token = call_log.set(calls)
    try:
        result = await gateway.generate_json(messages, JudgeOutput, task="json", temperature=0.0, max_tokens=2000)
        scores = validate(result.data, len(pairs))
    except JudgeOutputError as err:
        return {"judge_error": str(err), "judge_model": None, "judge_calls": [c.as_dict() for c in calls]}
    except LLMError as err:
        raise ItemError(f"judge failed: {err}", quota=looks_like_quota(str(err))) from err
    finally:
        call_log.reset(token)
    return {**scores.model_dump(), "judge_model": result.response.model,
            "pairs": [{"sentence": p.sentence, "n": p.n} for p in pairs], "judge_calls": [c.as_dict() for c in calls]}


def answer_config(run: RunConfig) -> AnswerConfig:
    return AnswerConfig(top_k=run.search.top_k)
