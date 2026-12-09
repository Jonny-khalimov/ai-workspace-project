"""Offline tests for Step 7 hybrid search: no database, no LLM quota.

The two SQL functions (keyword_search / vector_search) are replaced by fakes that return
prepared candidates, so the whole pipeline (rewrite -> fuse -> rerank) runs in memory.
"""

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest

import core.retrieval.search as search_module
from core.llm.catalog import ModelSpec
from core.llm.chains import ModelRef
from core.llm.errors import RateLimitedError
from core.ratelimit import Limit, MemoryRateLimiter
from core.retrieval.cache import LRUCache
from core.retrieval.fusion import Candidate, apply_article_boost, diversify, fuse, remove_near_duplicates, rrf_scores
from core.retrieval.query import HistoryMessage, find_refs, keyword_terms, rewrite_query, safe_term, should_rewrite
from core.retrieval.rerank import plan_rerank, rerank, rerank_order, token_budget
from core.retrieval.search import HybridSearcher, SearchConfig, SearchOptions, SearchState
from core.tokens import estimate_tokens
from tests.llm.fakes import HANG, FakeProvider, make_gateway, ref

pytestmark = pytest.mark.anyio
DOC_A, DOC_B = uuid4(), uuid4()


def cand(heading: str = "제1조(목적)", *, doc: UUID = DOC_A, index: int = 0, content: str | None = None,
         path: Sequence[str] | None = None) -> Candidate:
    return Candidate(
        chunk_id=uuid4(), document_id=doc, document_title="취업규칙",
        heading_path=list(path) if path is not None else ["취업규칙", "제1장 총칙", heading],
        chunk_index=index, chunk_type="text",
        content=content if content is not None else f"{heading} 본문 {uuid4().hex}",
    )


# --- Stage 1: query understanding -------------------------------------------------------


def test_article_refs_are_exact() -> None:
    refs = find_refs("제12조 내용과 제12조의2, 그리고 제3장")
    assert [r.label for r in refs.refs] == ["제12조", "제12조의2", "제3장"]
    assert not find_refs("12시에 점심, 12조원 예산").refs  # time and money are not articles
    assert find_refs("부칙 제1조").addenda


def test_rewrite_is_skipped_for_specific_queries_without_history() -> None:
    history = [HistoryMessage(role="user", content="연차는 며칠이에요?")]
    assert not should_rewrite("제12조", find_refs("제12조"), [], 40)
    assert not should_rewrite("가" * 40, find_refs(""), [], 40)
    assert should_rewrite("출장비 정산", find_refs(""), [], 40)
    assert should_rewrite("제12조", find_refs("제12조"), history, 40)  # history always needs a rewrite


@pytest.mark.parametrize("raw", ["'", "&", "|", "!", ":", "(", ")", "a'b", "x:*", "!(a|b)", "'; drop table chunks; --"])
def test_safe_term_strips_tsquery_operators(raw: str) -> None:
    assert not set(safe_term(raw)) & set("'&|!:()*;- ")


def test_keyword_terms_keep_korean_and_drop_operators() -> None:
    terms = keyword_terms(["제12조 'or' (연차휴가) & 출장비! a:b|c"])
    assert "제12조" in terms and "연차휴가" in terms and "출장비" in terms
    assert all(t and t == safe_term(t) for t in terms)
    assert len(terms) == len(set(terms))


# --- Stage 3: fusion --------------------------------------------------------------------


def test_rrf_math_and_weights() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    scores = rrf_scores({"keyword": [a, b], "vector": [b, c]}, {"keyword": 1.0, "vector": 1.0}, k=60)
    assert scores[a] == pytest.approx(1 / 61)
    assert scores[b] == pytest.approx(1 / 62 + 1 / 61)  # found by both: beats either single #1
    assert scores[c] == pytest.approx(1 / 62)
    assert scores[b] > scores[a]
    weighted = rrf_scores({"keyword": [a], "vector": [c]}, {"keyword": 2.0, "vector": 0.5}, k=60)
    assert weighted[a] == pytest.approx(2 / 61) and weighted[c] == pytest.approx(0.5 / 61)


def test_article_boost_only_for_the_exact_article() -> None:
    target = cand("제12조(경조사휴가)")
    others = [
        cand("제1조(목적)"), cand("제120조(기타)"), cand("제12조의2(특별휴가)"), cand("제5조(휴게)", content="낮 12시부터"),
        cand(path=["취업규칙", "부칙", "제12조(경과조치)"]),  # same number, but under 부칙
    ]
    apply_article_boost([target, *others], find_refs("제12조 내용"), boost=0.05)
    assert target.boosted and target.rrf == pytest.approx(0.05)
    assert not any(c.boosted for c in others)

    addenda = cand(path=["취업규칙", "부칙", "제1조(시행일)"])
    main = cand("제1조(목적)")
    apply_article_boost([addenda, main], find_refs("부칙 제1조"), boost=0.05)
    assert addenda.boosted and not main.boosted


def test_boosted_article_ranks_first_even_from_a_low_rank() -> None:
    keyword = [cand(f"제{n}조(x)", index=n) for n in range(1, 13)]  # 제12조 is only 12th
    for rank, c in enumerate(keyword, start=1):
        c.keyword_rank = rank
    fused = fuse(keyword, [], refs=find_refs("제12조"), weights={}, k=60, article_boost=0.05, max_per_doc=99, limit=15)
    assert fused[0].heading_path[-1] == "제12조(x)"


def test_near_duplicates_removed_but_small_overlap_kept() -> None:
    text = "경비는 교통비, 숙박비, 식비, 회의비로 구분한다. 각 경비의 한도는 직급에 따라 정한다."
    best = cand(content=text, index=1)
    dup = cand(content=text + " 추가 문장.", index=2)  # almost the same text
    neighbour = cand(content="한도는 직급에 따라 정한다. 도서구입비와 교육훈련비는 직무 관련 시에만 지급한다.", index=3)
    other_doc = cand(content=text, doc=DOC_B)  # same text in another document: not a duplicate
    assert remove_near_duplicates([best, dup, neighbour, other_doc]) == [best, neighbour, other_doc]


def test_per_document_cap_is_soft() -> None:
    a = [cand(doc=DOC_A, index=i) for i in range(5)]
    b = [cand(doc=DOC_B, index=i) for i in range(2)]
    mixed = diversify(a + b, max_per_doc=3, limit=5)
    assert [c.document_id for c in mixed] == [DOC_A] * 3 + [DOC_B] * 2  # B gets in despite lower ranks
    assert len(diversify(a, max_per_doc=3, limit=5)) == 5  # one document: still filled


# --- Stage 4: reranking -----------------------------------------------------------------

GROQ_SPEC = ModelSpec(max_context_tokens=131_072, supports_json=True, tokens_per_minute=8_000)
LITE_SPEC = ModelSpec(max_context_tokens=1_048_576, supports_json=True, tokens_per_minute=250_000)


def test_rerank_prompt_fits_the_smallest_model_in_the_chain() -> None:
    chain = [ModelRef("gemini", "lite", LITE_SPEC), ModelRef("groq", "q", GROQ_SPEC)]
    budget = token_budget(chain)
    assert budget == 6400  # 80% of Groq's 8K TPM, not of flash-lite's 250K
    long_chunks = [cand(content="연차휴가 " * 400) for _ in range(15)]
    plan = plan_rerank("연차는 며칠이에요?", long_chunks, 300, budget)
    assert plan.fits and len(plan.candidates) == 15 and plan.snippet_chars == 300
    assert all(len(line) < 320 for line in plan.messages[1].content.splitlines()[3:])
    assert plan.prompt_tokens == sum(estimate_tokens(m.content) for m in plan.messages)

    tight = plan_rerank("연차는 며칠이에요?", long_chunks, 300, 1500)  # forces shorter passages, then fewer
    assert tight.fits and tight.snippet_chars == 120 and 0 < len(tight.candidates) < 15


def rerank_json(scores: dict[int, float]) -> str:
    return json.dumps({"results": [{"id": i, "score": s, "reason": "근거"} for i, s in scores.items()]})


async def test_rerank_scores_and_ignores_made_up_ids() -> None:
    provider = FakeProvider("fake", {"m": [rerank_json({1: 2, 2: 9, 99: 10})]})
    gateway, _ = make_gateway({"fake": provider}, [ref("fake", "m")])
    a, b, c = cand(), cand(), cand()
    a.rrf, b.rrf, c.rrf = 0.03, 0.02, 0.01
    outcome = await rerank("질문", [a, b, c], gateway, snippet_chars=300, timeout_s=5)
    assert outcome.ok and outcome.scored == 2
    assert rerank_order([a, b, c]) == [b, a, c]  # unscored c goes last


def test_rrf_breaks_rerank_ties() -> None:
    a, b = cand(), cand()
    a.rerank = b.rerank = 8.0
    a.rrf, b.rrf = 0.01, 0.03
    assert rerank_order([a, b]) == [b, a]


# --- the whole pipeline with fake SQL ------------------------------------------------------


class FakeDB:
    """Stands in for the two SQL functions; records how they were called."""

    def __init__(self, keyword: list[Candidate], vector: list[Candidate]) -> None:
        self.keyword, self.vector = keyword, vector
        self.keyword_terms: list[list[str]] = []

    async def keyword_search(self, conn: Any, terms: Sequence[str], *_: Any) -> list[Candidate]:
        self.keyword_terms.append(list(terms))
        for rank, c in enumerate(self.keyword, start=1):
            c.keyword_rank = rank
        return [Candidate(**c.__dict__) for c in self.keyword]

    async def vector_search(self, conn: Any, vector: Sequence[float], *_: Any) -> list[Candidate]:
        for rank, c in enumerate(self.vector, start=1):
            c.vector_rank, c.vector_similarity = rank, 0.9 - rank / 100
        return [Candidate(**c.__dict__) for c in self.vector]


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> FakeDB:
    chunks = [cand(f"제{n}조(x)", index=n) for n in range(1, 6)]
    db = FakeDB(keyword=chunks[:3], vector=[chunks[2], chunks[3], chunks[4]])

    @asynccontextmanager
    async def no_connection(pool: Any, claims: Any) -> AsyncIterator[None]:
        yield None

    async def scan(conn: Any) -> str:
        return "iterative_scan"

    monkeypatch.setattr(search_module, "user_connection", no_connection)
    monkeypatch.setattr(search_module, "keyword_search", db.keyword_search)
    monkeypatch.setattr(search_module, "vector_search", db.vector_search)
    monkeypatch.setattr(search_module, "detect_vector_scan", scan)
    return db


def searcher_with(script: list[str | Exception], *, real_time: bool = False, **config: Any) -> tuple[HybridSearcher, FakeProvider]:
    provider = FakeProvider("fake", {"m": script})
    embed_spec = ModelSpec(max_context_tokens=2048, supports_embeddings=True)
    gateway, _ = make_gateway({"fake": provider}, [ref("fake", "m")], embedding=ref("fake", "emb", embed_spec),
                              real_time=real_time)
    return HybridSearcher(None, gateway, SearchConfig(**config), SearchState()), provider  # type: ignore[arg-type]


TEAM = [uuid4()]
REWRITE = json.dumps({"standalone_query": "출장비 정산 방법", "keywords": ["출장비", "정산"], "expanded_terms": ["경비", "비용"]})


async def test_full_pipeline_rewrites_fuses_and_reranks(fake_db: FakeDB) -> None:
    searcher, provider = searcher_with([REWRITE, rerank_json({1: 9, 2: 4, 3: 3, 4: 1, 5: 2})])
    response = await searcher.search("출장비 정산", {}, TEAM, top_k=3, options=SearchOptions(debug=True))

    assert response.rewrite_status == "rewritten" and response.expanded_terms == ["경비", "비용"]
    assert "경비" in fake_db.keyword_terms[0]  # expanded terms reach the keyword search
    assert response.reranked and response.has_relevant_results
    assert response.results[0].scores.rerank == 9  # the reranker's favourite comes first
    assert response.results[0].heading_path[-1] == "제3조(x)"  # found by both searches
    assert response.results[0].scores.keyword_rank == 3 and response.results[0].scores.vector_rank == 1
    assert {"rewrite", "keyword", "vector", "embed", "fusion", "rerank", "total"} <= set(response.timings_ms)
    assert response.models.rewrite == "m" and response.models.rerank == "m" and response.models.embedding == "emb"
    assert response.debug is not None and len(response.debug.candidates) == 5


async def test_rewrite_failure_falls_back_to_the_original_query(fake_db: FakeDB) -> None:
    error = RateLimitedError("quota", provider="fake", model="m", status_code=429)
    searcher, _ = searcher_with([error, error, error, error, rerank_json({1: 8})])
    response = await searcher.search("출장비 정산", {}, TEAM)
    assert response.rewrite_status == "failed" and response.standalone_query == "출장비 정산"
    assert response.results and any("rewriting failed" in w for w in response.warnings)


async def test_rewrite_timeout_falls_back(fake_db: FakeDB) -> None:
    searcher, _ = searcher_with([HANG], real_time=True, rewrite_timeout_s=0.05)
    response = await searcher.search("출장비 정산", {}, TEAM, options=SearchOptions(rerank=False))
    assert response.rewrite_status == "failed" and response.results


async def test_rerank_failure_keeps_the_fused_order(fake_db: FakeDB) -> None:
    searcher, _ = searcher_with(["not json", "still not json"])
    fused = await searcher.search("제3조", {}, TEAM, options=SearchOptions(rerank=False))
    failed = await searcher.search("제3조", {}, TEAM)
    assert not failed.reranked and failed.has_relevant_results  # cannot judge: do not block
    assert [r.chunk_id for r in failed.results] == [r.chunk_id for r in fused.results]
    assert any("Reranking failed" in w for w in failed.warnings)


@pytest.mark.parametrize(("best", "expected"), [(3.9, False), (4.0, True), (9.0, True)])
async def test_has_relevant_results_threshold(fake_db: FakeDB, best: float, expected: bool) -> None:
    searcher, _ = searcher_with([rerank_json({1: best, 2: 1, 3: 0, 4: 0, 5: 0})], relevance_threshold=4.0)
    response = await searcher.search("제3조", {}, TEAM)  # names an article: no rewrite call
    assert response.reranked and response.has_relevant_results is expected


async def test_caches_avoid_repeat_calls(fake_db: FakeDB) -> None:
    searcher, provider = searcher_with([REWRITE])
    for _ in range(3):
        response = await searcher.search("출장비 정산", {}, TEAM, options=SearchOptions(rerank=False))
    assert response.rewrite_status == "cached"
    assert provider.calls.count("m") == 1  # one rewrite
    assert len([c for c in provider.calls if c.startswith("emb:query")]) == 1  # one query embedding


async def test_follow_up_uses_history(fake_db: FakeDB) -> None:
    standalone = json.dumps({"standalone_query": "신입 직원의 연차휴가는 며칠인가요?", "keywords": ["신입", "연차휴가"],
                             "expanded_terms": []})
    searcher, _ = searcher_with([standalone])
    history = [HistoryMessage(role="user", content="연차는 며칠이에요?"), HistoryMessage(role="assistant", content="15일입니다.")]
    response = await searcher.search("그럼 신입은요?", {}, TEAM, history=history, options=SearchOptions(rerank=False))
    assert response.standalone_query == "신입 직원의 연차휴가는 며칠인가요?"
    assert "연차휴가" in fake_db.keyword_terms[0]


async def test_rewrite_query_only_swallows_llm_errors() -> None:
    provider = FakeProvider("fake", {"m": [RuntimeError("boom")]})
    gateway, _ = make_gateway({"fake": provider}, [ref("fake", "m")])
    with pytest.raises(RuntimeError):  # only LLM errors and timeouts are expected; bugs still surface
        await rewrite_query("질문", [], gateway, LRUCache(4), timeout_s=1)


# --- small building blocks ------------------------------------------------------------------


def test_lru_cache_evicts_least_recently_used() -> None:
    cache: LRUCache[str, int] = LRUCache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1  # a is now the most recent
    cache.put("c", 3)
    assert cache.get("b") is None and cache.get("a") == 1 and cache.get("c") == 3


async def test_rate_limiter_fixed_window() -> None:
    now = [0.0]
    limiter = MemoryRateLimiter(clock=lambda: now[0])
    search = Limit("search_minute", 2, 60)
    assert (await limiter.hit(search, "u")).allowed and (await limiter.hit(search, "u")).allowed
    blocked = await limiter.hit(search, "u")
    assert not blocked.allowed and blocked.retry_after_s == 60
    assert (await limiter.hit(search, "other")).allowed  # per user
    now[0] = 60.0  # next window
    assert (await limiter.hit(search, "u")).allowed
