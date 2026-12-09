"""Offline tests for the eval harness: cache keys, caching provider, resume, dry-run estimates,
YAML configs, judge output validation, dataset validation and failure classification."""

import itertools
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from core.llm.base import LLMProvider
from core.llm.types import ChatMessage, Completion, EmbedTask
from core.retrieval.query import HistoryMessage
from evals.cache import CacheMissError, CachingProvider, DiskCache, QuotaExhaustedError, UsageLedger, cache_key, call_log
from evals.config import parse_config
from evals.estimate import estimate
from evals.failures import classify_answer, classify_retrieval
from evals.generate_dataset import DraftItem, check_items, validate_draft
from evals.judge import JudgeOutput, JudgeOutputError, JudgedCitation, JudgedClaim, build_messages, snap_correctness, validate
from evals.run_eval import append_record, done_ids, read_records
from evals.schema import EvalItem, GoldSource

pytestmark = pytest.mark.anyio

MSGS = [ChatMessage(role="system", content="s"), ChatMessage(role="user", content="연차는 며칠?")]


# --- cache keys -----------------------------------------------------------------------------


def test_cache_key_stable_and_sensitive() -> None:
    base = {"op": "json", "messages": [{"role": "user", "content": "a"}], "temperature": 0.0}
    assert cache_key("m", base) == cache_key("m", dict(reversed(list(base.items()))))  # key order does not matter
    assert cache_key("m", base) != cache_key("other-model", base)
    assert cache_key("m", base) != cache_key("m", {**base, "temperature": 0.2})
    assert cache_key("m", base) != cache_key("m", {**base, "messages": [{"role": "user", "content": "b"}]})


# --- caching provider -----------------------------------------------------------------------


class FakeProvider(LLMProvider):
    name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
                       max_tokens: int | None = None) -> Completion:
        self.calls += 1
        return Completion(text=f"answer {self.calls}", tokens_in=10, tokens_out=3)

    async def stream(self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
                     max_tokens: int | None = None) -> AsyncIterator[Completion]:
        self.calls += 1
        for piece in ("15", "일"):
            yield Completion(text=piece)
        yield Completion(tokens_in=7, tokens_out=2)

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        self.calls += 1
        return [[float(len(t)), 0.0] for t in texts]


def caching(tmp_path: Path, *, offline: bool = False) -> tuple[CachingProvider, FakeProvider]:
    inner = FakeProvider()
    clock = itertools.count(0, 1000).__next__  # time jumps: the per-minute limiter never waits in tests
    provider = CachingProvider(inner, DiskCache(tmp_path), UsageLedger(tmp_path), offline=offline,
                               clock=lambda: float(clock()))
    return provider, inner


async def test_miss_then_hit(tmp_path: Path) -> None:
    provider, inner = caching(tmp_path)
    calls: list = []
    token = call_log.set(calls)
    try:
        first = await provider.generate("gemini-3.5-flash-lite", MSGS, temperature=0.0)
        second = await provider.generate("gemini-3.5-flash-lite", MSGS, temperature=0.0)
    finally:
        call_log.reset(token)
    assert inner.calls == 1 and first.text == second.text == "answer 1"
    assert [c.cached for c in calls] == [False, True]
    assert calls[1].tokens_in == 10  # a hit reports the ORIGINAL usage
    assert UsageLedger(tmp_path).used("gemini-3.5-flash-lite")["requests"] == 1  # only the real call counts


async def test_stream_is_cached(tmp_path: Path) -> None:
    provider, inner = caching(tmp_path)
    for _ in range(2):
        pieces = [p async for p in provider.stream("gemini-3.5-flash-lite", MSGS)]
        assert "".join(p.text for p in pieces) == "15일"
        assert pieces[-1].tokens_out == 2
    assert inner.calls == 1


async def test_embeddings_cached_per_text(tmp_path: Path) -> None:
    provider, inner = caching(tmp_path)
    await provider.embed("gemini-embedding-001", ["가", "나나"], task="document", dim=2)
    vectors = await provider.embed("gemini-embedding-001", ["나나", "다다다"], task="document", dim=2)
    assert vectors == [[2.0, 0.0], [3.0, 0.0]]
    assert inner.calls == 2 and provider.cache.hits == 1  # only "다다다" was new


async def test_offline_miss_and_quota(tmp_path: Path) -> None:
    provider, _ = caching(tmp_path, offline=True)
    with pytest.raises(CacheMissError):
        await provider.generate("gemini-3.5-flash-lite", MSGS)
    online, _ = caching(tmp_path)
    UsageLedger(tmp_path).add("gemini-3.8-flash", 19, 0)  # RPD 20, cap at 95% = 19
    with pytest.raises(QuotaExhaustedError):
        await online.generate("gemini-3.8-flash", MSGS)


# --- resume ---------------------------------------------------------------------------------


def test_resume_skips_done_items_and_retries_errors(tmp_path: Path) -> None:
    path = tmp_path / "items" / "run.jsonl"
    append_record(path, {"id": "s001", "first_hit_rank": 1})
    append_record(path, {"id": "s002", "error": "rerank failed: 429"})
    assert done_ids(path) == {"s001"}  # s002 will be tried again
    append_record(path, {"id": "s002", "first_hit_rank": 2})
    assert done_ids(path) == {"s001", "s002"}
    assert {r["id"]: r.get("first_hit_rank") for r in read_records(path)} == {"s001": 1, "s002": 2}


# --- YAML configs ---------------------------------------------------------------------------


CONFIG = {
    "name": "t",
    "defaults": {"search": {"rerank": True}, "models": {"rerank": ["gemini-3.5-flash-lite"], "judge": ["j"]}},
    "runs": [
        {"name": "keyword", "search": {"mode": "keyword", "rerank": False}},
        {"name": "hybrid_rerank"},
        {"name": "merged", "ingestion": {"merge_small_articles": True}},
    ],
}


def test_config_defaults_are_merged() -> None:
    cfg = parse_config(json.loads(json.dumps(CONFIG)))
    keyword, hybrid, merged = cfg.runs
    assert keyword.search.mode == "keyword" and not keyword.search.rerank
    assert hybrid.search.mode == "hybrid" and hybrid.search.rerank
    assert hybrid.models.as_chains() == {"rerank": ["gemini-3.5-flash-lite"], "json": ["j"]}
    assert keyword.ingestion.key() == hybrid.ingestion.key() != merged.ingestion.key()
    assert len(cfg.ingestions()) == 2  # two different ingestions -> two eval teams


def test_config_rejects_typos_and_duplicates() -> None:
    with pytest.raises(ValidationError):
        parse_config({"name": "t", "runs": [{"name": "a", "search": {"rerankk": True}}]})
    with pytest.raises(ValidationError):
        parse_config({"name": "t", "runs": [{"name": "a"}, {"name": "a"}]})


# --- dry-run estimates ----------------------------------------------------------------------


def test_dry_run_estimate_counts_shared_calls_once(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, gemini_model=["gemini-3.5-flash-lite"], groq_model=["qwen/qwen3.8-27b"],
                        groq_api_key="x")
    items = [
        EvalItem(id="s1", category="simple", question="연차는?", gold_sources=[GoldSource(document="취업규칙")]),
        EvalItem(id="s2", category="simple", question="취업규칙에서 정한 1년간 80퍼센트 이상 출근한 직원의 연차휴가 일수는 며칠인가요?",
                 gold_sources=[GoldSource(document="취업규칙")]),
    ]
    cfg = parse_config(json.loads(json.dumps(CONFIG)))
    found = {(e.model, e.task): e.requests for e in estimate(cfg, items, settings, DiskCache(tmp_path))}
    assert found[("qwen/qwen3.8-27b", "rewrite")] == 1  # only the short question; shared by the 3 runs
    assert found[("gemini-embedding-001", "embed (queries)")] == 2  # keyword-only run needs no embeddings
    assert found[("gemini-3.5-flash-lite", "rerank")] == 4  # 2 items × 2 rerank runs (different ingestions)
    assert found[("gemini-embedding-001", "embed (documents)")] >= 2  # nothing cached yet, two ingestions
    worst = {(e.model, e.task): e.worst for e in estimate(cfg, items, settings, DiskCache(tmp_path))}
    assert worst[("gemini-3.5-flash-lite", "rerank")] == 4 * 2 * 2  # × 2 attempts × JSON repair
    assert worst[("gemini-3.5-flash-lite", "rewrite")] == 4  # fast chain fallback: 2 attempts × repair


# --- judge output validation ----------------------------------------------------------------


def judged(*supported: bool, correctness: float = 1.0) -> JudgeOutput:
    return JudgeOutput(correctness=correctness, claims=[JudgedClaim(claim="연차 15일", supported=True),
                                                       JudgedClaim(claim="25일 한도", supported=False)],
                       citations=[JudgedCitation(pair=i, supported=s) for i, s in enumerate(supported)])


def test_judge_validation() -> None:
    scores = validate(judged(True, False), n_pairs=2)
    assert scores.faithfulness == 0.5 and scores.citation_supported == [True, False]
    assert scores.unsupported_claims == ["25일 한도"]
    with pytest.raises(JudgeOutputError, match="not judged"):
        validate(judged(True), n_pairs=2)
    with pytest.raises(JudgeOutputError, match="does not exist"):
        validate(judged(True, True, True), n_pairs=2)
    duplicate = JudgeOutput(correctness=1, citations=[JudgedCitation(pair=0, supported=True)] * 2)
    with pytest.raises(JudgeOutputError, match="twice"):
        validate(duplicate, n_pairs=1)
    assert validate(JudgeOutput(correctness=1), n_pairs=0).faithfulness is None  # no claims


def test_judge_json_schema_and_snapping() -> None:
    with pytest.raises(ValidationError):
        JudgeOutput.model_validate_json('{"correctness": 2}')
    with pytest.raises(ValidationError):
        JudgeOutput.model_validate_json('{"correctness": 1, "claims": [{"claim": "x"}]}')  # missing "supported"
    assert snap_correctness(0.7) == 0.5 and snap_correctness(0.8) == 1.0 and snap_correctness(0.2) == 0.0


# --- dataset items --------------------------------------------------------------------------


def test_item_consistency_rules() -> None:
    with pytest.raises(ValidationError):
        EvalItem(id="n1", category="no_answer", question="q", expected_behavior="refuse",
                 gold_sources=[GoldSource(document="취업규칙")])
    with pytest.raises(ValidationError):
        EvalItem(id="f1", category="follow_up", question="그럼요?", gold_sources=[GoldSource(document="취업규칙")])


def test_drafts_are_validated_against_the_corpus() -> None:
    good = DraftItem(question="결혼하면 휴가 며칠 줘요?", gold_sources=[GoldSource(document="취업규칙", section="제12조")],
                     key_facts=["5일"])
    assert validate_draft("simple", good) is None
    wrong_fact = good.model_copy(update={"key_facts": ["7일"]})
    assert "not in the gold text" in (validate_draft("simple", wrong_fact) or "")
    missing_article = good.model_copy(update={"gold_sources": [GoldSource(document="취업규칙", section="제99조")]})
    assert "not found" in (validate_draft("simple", missing_article) or "")
    assert "name 제N조" in (validate_draft("article_ref", good) or "")
    assert "two documents" in (validate_draft("multi_doc", good) or "")
    table = DraftItem(question="과장 해외 숙박비 한도는?", gold_sources=[GoldSource(document="경비 처리 규정", section="제4조")],
                      key_facts=["US$250"])
    assert validate_draft("table", table) is None
    follow = DraftItem(question="그럼 부장은요?", key_facts=["150,000원"],
                       gold_sources=[GoldSource(document="경비 처리 규정", section="제4조")],
                       history=[HistoryMessage(role="user", content="국내 숙박비 한도?"),
                                HistoryMessage(role="assistant", content="사원은 10만 원입니다.")])
    assert validate_draft("follow_up", follow) is None
    either = good.model_copy(update={"gold_sources": [GoldSource(document="취업규칙 (2026년 개정)|취업규칙", section="제12조")]})
    assert validate_draft("simple", either) is None  # 본인 결혼 5일: same in both versions
    differs = DraftItem(question="배우자 출산휴가는 며칠?", key_facts=["20일"],
                        gold_sources=[GoldSource(document="취업규칙 (2026년 개정)|취업규칙", section="제12조")])
    assert "versions differ" in (validate_draft("simple", differs) or "")  # 2025 says 10일


def test_review_check_and_facts_not_in_gold() -> None:
    trap = EvalItem(id="v9", category="version", question="법인카드 잃어버리면 어떻게 해요?", key_facts=["삭제|없"],
                    gold_sources=[GoldSource(document="취업규칙", section="제14조")])
    assert check_items([trap]) == ["v9: key fact '삭제|없' is not in the gold text"]
    assert check_items([trap.model_copy(update={"facts_in_gold": False})]) == []  # facts describe the change
    gone = trap.model_copy(update={"gold_sources": [GoldSource(document="취업규칙 (2026년 개정)", section="제14조")],
                                   "facts_in_gold": False})
    assert "not found" in check_items([gone])[0]  # the gold article itself is still checked


def test_judge_note_reaches_the_judge_only_when_set() -> None:
    common = {"question": "배우자도 되나요?", "history": [], "reference_facts": ["300,000원"], "reference_text": "",
              "answer": "네.", "sources": [], "pairs": []}
    assert "ALSO REQUIRED" not in build_messages(**common)[1].content
    note = build_messages(**common, judge_note="the spouse IS covered")[1].content
    assert "ALSO REQUIRED FOR correctness = 1:\nthe spouse IS covered" in note


# --- failure classification -----------------------------------------------------------------

ITEM = EvalItem(id="s1", category="simple", question="연차는?", gold_sources=[GoldSource(document="취업규칙", section="제10조")],
                key_facts=["15일"])


def test_retrieval_failure_causes() -> None:
    base = {"reranked": True, "has_relevant_results": True, "results": [{}]}
    assert classify_retrieval(ITEM, {**base, "first_hit_rank": 2}) is None
    assert classify_retrieval(ITEM, {**base, "first_hit_rank": None, "candidate_gold_ranks": [None]}) == "retrieval_miss"
    assert classify_retrieval(ITEM, {**base, "first_hit_rank": None, "candidate_gold_ranks": [7]}) == "rerank_wrong"
    assert classify_retrieval(ITEM, {**base, "reranked": False, "first_hit_rank": None,
                                     "candidate_gold_ranks": [7]}) == "ranking"
    assert classify_retrieval(ITEM, {**base, "has_relevant_results": False, "first_hit_rank": 1}) == "false_refusal"


def test_answer_failure_causes() -> None:
    gold_source = {"n": 1, "title": "취업규칙", "heading_path": ["취업규칙", "제3장", "제10조(연차휴가)"]}
    ok = {"refused": False, "answer": "연차는 15일입니다[1].", "sources": [gold_source], "citations": [gold_source],
          "judge": {"correctness": 1.0, "citation_supported": [True]}}
    assert classify_answer(ITEM, ok) is None
    assert classify_answer(ITEM, {**ok, "refused": True}) == "false_refusal"
    assert classify_answer(ITEM, {**ok, "judge": {"correctness": 0.0}}) == "answer_wrong"
    assert classify_answer(ITEM, {**ok, "answer": "Fifteen days [1]."}) == "wrong_language"
    assert classify_answer(ITEM, {**ok, "citations": []}) == "missing_citation"
    assert classify_answer(ITEM, {**ok, "sources": [], "judge": {"correctness": 0.0}}) == "retrieval_miss"


def test_fake_llm_mode_gives_a_keyless_eval_gateway(tmp_path: Path) -> None:
    """Step 14: `run_eval --smoke --offline` (CI) uses the FakeProvider: no keys, no cache files."""
    from evals.cache import make_gateway

    settings = Settings(_env_file=None, llm_mode="fake")  # type: ignore[call-arg]
    gateway = make_gateway(settings, DiskCache(tmp_path), UsageLedger(tmp_path),
                           chains={"rerank": ["gemini-3.5-flash-lite"]}, embedding_model="gemini-embedding-001")
    assert list(gateway.providers) == ["fake"]
    assert gateway.chains["rerank"][0].model == "fake-llm"
    assert gateway.embedding is not None and gateway.embedding.model == "fake-embedding"
    assert not any(tmp_path.iterdir())
