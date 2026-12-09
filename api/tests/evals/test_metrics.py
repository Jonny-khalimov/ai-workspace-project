"""Offline tests for the evaluation metrics (hand-made examples, no database, no LLM)."""

import pytest

from evals.gold import chunk_matches, fact_present, numbers_in, section_matches
from evals.metrics.aggregate import fallback_rate, percentile, usage_summary
from evals.metrics.answers import CitedSource, citation_pairs, citation_precision, citation_recall, is_refusal, key_fact_score, language_match
from evals.metrics.refusal import RefusalRow, ScoredRow, recommend_threshold, refusal_metrics, threshold_sweep
from evals.metrics.retrieval import (
    Retrieved,
    all_found_at,
    first_hit_rank,
    gold_ranks,
    hit_at,
    reciprocal_rank,
    recall_at,
    summarize,
)
from evals.schema import GoldSource

RULES = "취업규칙"


def r(title: str, *path: str) -> Retrieved:
    return Retrieved(title, [title, *path])


# --- gold matching by heading path ------------------------------------------------------


def test_article_match_is_exact() -> None:
    gold = GoldSource(document=RULES, section="제1조")
    assert chunk_matches(RULES, [RULES, "제1장 총칙", "제1조(목적)"], gold)
    assert not chunk_matches(RULES, [RULES, "제3장 휴가", "제12조(경조사휴가)"], gold)  # 제12 is not 제1
    assert not chunk_matches(RULES, [RULES, "부칙", "제1조(시행일)"], gold)  # 부칙 제1조 is a different article


def test_addenda_article_needs_addenda_heading() -> None:
    gold = GoldSource(document=RULES, section="부칙 제1조")
    assert chunk_matches(RULES, [RULES, "부칙", "제1조(시행일)"], gold)
    assert not chunk_matches(RULES, [RULES, "제1장 총칙", "제1조(목적)"], gold)


def test_document_title_must_match() -> None:
    gold = GoldSource(document="취업규칙 (2026년 개정)", section="제10조")
    assert chunk_matches("취업규칙 (2026년 개정)", ["취업규칙 (2026년 개정)", "제3장", "제10조(연차휴가)"], gold)
    assert not chunk_matches(RULES, [RULES, "제3장", "제10조(연차휴가)"], gold)  # v1 is not v2


def test_either_document_alternatives() -> None:
    gold = GoldSource(document="취업규칙 (2026년 개정)|취업규칙", section="제4조")
    assert gold.documents == ["취업규칙 (2026년 개정)", "취업규칙"]
    assert chunk_matches(RULES, [RULES, "제2장", "제4조(근무시간)"], gold)
    assert chunk_matches("취업규칙 (2026년 개정)", ["취업규칙 (2026년 개정)", "제2장", "제4조(근무시간)"], gold)
    assert not chunk_matches("경비 처리 규정", ["경비 처리 규정", "제4조(출장비 지급 기준)"], gold)


def test_merged_article_range_contains_each_article() -> None:
    path = [RULES, "제1장 총칙", "제1조(목적) ~ 제3조(정의)"]
    assert section_matches(path, "제2조")
    assert section_matches(path, "제3조")
    assert not section_matches(path, "제4조")


def test_plain_heading_match() -> None:
    assert section_matches(["복리후생 안내", "경조금"], "경조금")
    assert section_matches(["신입사원 온보딩 가이드", "3. 첫 주에 할 일"], "3. 첫 주에 할 일")
    assert section_matches(["신입사원 온보딩 가이드", "3. 첫 주에 할 일"], "3.첫 주에 할일")  # spaces ignored
    assert not section_matches(["복리후생 안내", "건강검진"], "경조금")
    assert section_matches(["보도자료"], "")  # empty section = the whole document


# --- key facts ----------------------------------------------------------------------------


def test_numbers_by_value() -> None:
    assert 1_000_000 in numbers_in("경조금은 100만 원입니다")
    assert 1_000_000 in numbers_in("1,000,000원")
    assert 12_000 in numbers_in("식비는 1만 2천 원까지")


def test_fact_present() -> None:
    assert fact_present("1,000,000원", "본인 결혼 경조금은 100만 원이에요.")
    assert fact_present("15일", "연차는 15일 [1].")
    assert not fact_present("16일", "연차는 15일입니다.")
    assert fact_present("OTP 앱", "OTP앱으로 인증합니다")  # text: substring without spaces
    assert fact_present("90일|90 days", "Change it every 90 days.")
    assert fact_present("2026년 3월 1일", "2026년 3월 1일부터 시행")


def test_key_fact_score() -> None:
    assert key_fact_score(["15일", "80퍼센트"], "15일을 줍니다") == 0.5
    assert key_fact_score([], "anything") is None


# --- retrieval metrics --------------------------------------------------------------------

GOLD_12 = [GoldSource(document=RULES, section="제12조")]


def test_hit_mrr_on_example() -> None:
    results = [r(RULES, "제3장", "제10조(연차휴가)"), r(RULES, "제3장", "제12조(경조사휴가)"), r("복리후생 안내", "경조금")]
    ranks = gold_ranks(results, GOLD_12)
    assert ranks == [2]
    first = first_hit_rank(ranks)
    assert (hit_at(first, 1), hit_at(first, 3)) == (0.0, 1.0)
    assert reciprocal_rank(first) == 0.5
    assert reciprocal_rank(None) == 0.0
    assert reciprocal_rank(6, k=5) == 0.0


def test_recall_multi_document() -> None:
    golds = [GoldSource(document=RULES, section="제12조"), GoldSource(document="복리후생 안내", section="경조금")]
    only_first = gold_ranks([r(RULES, "제3장", "제12조(경조사휴가)")], golds)
    both = gold_ranks([r("복리후생 안내", "경조금"), r(RULES, "제3장", "제12조(경조사휴가)")], golds)
    assert recall_at(only_first, 5) == 0.5 and all_found_at(only_first, 5) == 0.0
    assert both == [2, 1] and recall_at(both, 5) == 1.0 and all_found_at(both, 5) == 1.0


def test_summarize() -> None:
    summary = summarize([[1], [3], [None], [2, None]])
    assert summary["hit@1"] == 0.25
    assert summary["hit@3"] == 0.75
    assert summary["mrr"] == round((1 + 1 / 3 + 0 + 1 / 2) / 4, 4)
    assert summary["recall@5"] == round((1 + 1 + 0 + 0.5) / 4, 4)
    assert summary["n_multi"] == 1 and summary["all_found@5_multi"] == 0.0


# --- refusal metrics ----------------------------------------------------------------------


def test_refusal_metrics() -> None:
    rows = [RefusalRow(False, True), RefusalRow(False, False), RefusalRow(True, False), RefusalRow(True, True),
            RefusalRow(True, False), RefusalRow(True, False)]
    m = refusal_metrics(rows)
    assert m["refusal_accuracy"] == 0.5
    assert m["false_refusal_rate"] == 0.25


def test_threshold_sweep_trade_off() -> None:
    rows = [ScoredRow(True, 9, True), ScoredRow(True, 5, True), ScoredRow(False, 3, True), ScoredRow(False, 1, True),
            ScoredRow(True, None, True), ScoredRow(False, None, False)]
    sweep = {s["threshold"]: s for s in threshold_sweep(rows, [2, 4, 6])}
    assert sweep[2]["refusal_accuracy"] == round(2 / 3, 4) and sweep[2]["false_refusal_rate"] == 0.0
    assert sweep[4]["refusal_accuracy"] == 1.0 and sweep[4]["false_refusal_rate"] == 0.0
    assert sweep[6]["false_refusal_rate"] == round(1 / 3, 4)  # 5 < 6: a real question is now refused
    assert recommend_threshold(list(sweep.values())) == 4


# --- citations ----------------------------------------------------------------------------


def test_citation_pairs() -> None:
    answer = "연차는 15일입니다[1]. 3년 이상이면 가산됩니다[1][2].\n경조금은 100만 원입니다 [3]\n감사합니다."
    pairs = [(p.sentence, p.n) for p in citation_pairs(answer)]
    assert pairs == [("연차는 15일입니다.", 1), ("3년 이상이면 가산됩니다.", 1), ("3년 이상이면 가산됩니다.", 2),
                     ("경조금은 100만 원입니다", 3)]


def test_citation_precision_and_recall() -> None:
    assert citation_precision([True, True, False, True]) == 0.75
    assert citation_precision([]) is None
    golds = [GoldSource(document=RULES, section="제12조"), GoldSource(document="복리후생 안내", section="경조금")]
    cited = [CitedSource(1, RULES, [RULES, "제3장", "제12조(경조사휴가)"]), CitedSource(2, RULES, [RULES, "제5조(휴게)"])]
    assert citation_recall(cited, golds) == 0.5
    assert citation_recall([], []) is None


def test_language_and_refusal() -> None:
    assert language_match("연차는 며칠?", "15일입니다.")
    assert not language_match("How many leave days?", "15일입니다.")
    assert is_refusal("not_found", "")
    assert is_refusal("complete", "제공된 문서에서 찾을 수 없습니다.")
    assert not is_refusal("complete", "연차는 15일입니다.")


# --- aggregate ----------------------------------------------------------------------------


def test_percentile_and_usage() -> None:
    assert percentile([4, 1, 3, 2], 50) == 2
    assert percentile([4, 1, 3, 2], 95) == 4
    assert percentile([], 50) is None
    usage = usage_summary([
        {"op": "json", "model": "m", "tokens_in": 100, "tokens_out": 10, "cost_usd": 0.001, "cached": True},
        {"op": "embed", "model": "e", "tokens_in": 20, "tokens_out": 0, "cost_usd": 0.0, "cached": False},
    ])
    assert usage["calls"] == 2 and usage["live_calls"] == 1 and usage["tokens_in"] == 120
    assert fallback_rate(["a", "a", "b", None], "a") == pytest.approx(1 / 3, abs=1e-4)
