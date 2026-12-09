"""Turn saved item records into run metrics. Pure functions: re-run any time for free."""

from collections import Counter
from collections.abc import Sequence
from typing import Any

from evals.metrics.aggregate import fallback_rate, mean_of, percentile, usage_summary
from evals.metrics.answers import CitedSource, citation_precision, citation_recall, key_fact_score, language_match
from evals.metrics.refusal import RefusalRow, ScoredRow, recommend_threshold, refusal_metrics, threshold_sweep
from evals.metrics.retrieval import summarize as summarize_retrieval
from evals.schema import EvalItem


def _ok(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if not r.get("error")]


def _latency(records: Sequence[dict[str, Any]]) -> dict[str, float | None]:
    values = [float(r["latency_ms"]) for r in records if r.get("latency_ms") is not None]
    return {"p50_ms": percentile(values, 50), "p95_ms": percentile(values, 95)}


def _calls(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in records:
        out.extend(r.get("calls", []))
        out.extend((r.get("judge") or {}).get("judge_calls", []))
    return out


def retrieval_metrics(items: dict[str, EvalItem], records: Sequence[dict[str, Any]], *, k: int = 5,
                      thresholds: Sequence[float] = (), primary_rerank: str | None = None) -> dict[str, Any]:
    ok = _ok(records)
    answerable = [r for r in ok if items[r["id"]].answerable]
    by_category: dict[str, Any] = {}
    for category in sorted({items[r["id"]].category for r in answerable}):
        rows = [r for r in answerable if items[r["id"]].category == category]
        by_category[category] = summarize_retrieval([r["gold_ranks"] for r in rows], k)
    refusal = refusal_metrics([RefusalRow(items[r["id"]].answerable, not r["has_relevant_results"]) for r in ok])
    scored = [ScoredRow(items[r["id"]].answerable, r.get("best_rerank"), bool(r["results"])) for r in ok]
    sweep = threshold_sweep(scored, thresholds) if thresholds and any(r.get("reranked") for r in ok) else []
    return {
        "items": len(records),
        "errors": len(records) - len(ok),
        "retrieval": summarize_retrieval([r["gold_ranks"] for r in answerable], k),
        "by_category": by_category,
        "refusal": refusal if any(r.get("reranked") for r in ok) else None,
        "threshold_sweep": sweep,
        "recommended_threshold": recommend_threshold(sweep) if sweep else None,
        "latency": _latency(ok),
        "usage": usage_summary(_calls(ok)),
        "rerank_fallback_rate": fallback_rate([(r.get("models") or {}).get("rerank") for r in ok], primary_rerank),
    }


def answer_metrics(items: dict[str, EvalItem], records: Sequence[dict[str, Any]], *,
                   primary_answer: str | None = None) -> dict[str, Any]:
    ok = _ok(records)
    judged = [r for r in ok if r.get("judge") and not r["judge"].get("judge_error")]
    answerable = [r for r in ok if items[r["id"]].answerable]
    facts = [key_fact_score(items[r["id"]].key_facts, r["answer"]) for r in answerable if not r["refused"]]
    # A false refusal is a wrong answer: count it as 0 for the key-fact score too.
    facts += [0.0 for r in answerable if r["refused"] and items[r["id"]].key_facts]
    precision_values = []
    for r in judged:
        precision_values.append(citation_precision(r["judge"].get("citation_supported", [])))
    recall_values = [
        citation_recall([CitedSource(c["n"], c["title"], c["heading_path"]) for c in r["citations"]],
                        items[r["id"]].gold_sources)
        for r in answerable if not r["refused"]
    ]
    by_category: dict[str, Any] = {}
    for category in sorted({items[r["id"]].category for r in judged}):
        rows = [r for r in judged if items[r["id"]].category == category]
        by_category[category] = {
            "n": len(rows),
            "correctness": mean_of([r["judge"]["correctness"] for r in rows]),
            "faithfulness": mean_of([r["judge"].get("faithfulness") for r in rows]),
        }
    models = Counter(r.get("model") for r in ok if r.get("model"))
    return {
        "items": len(records),
        "errors": len(records) - len(ok),
        "judge_errors": sum(1 for r in ok if (r.get("judge") or {}).get("judge_error")),
        "correctness_key_facts": mean_of(facts),
        "correctness_judge": mean_of([r["judge"]["correctness"] for r in judged if items[r["id"]].answerable]),
        "faithfulness": mean_of([r["judge"].get("faithfulness") for r in judged if not r["refused"]]),
        "citation_precision": mean_of(precision_values),
        "citation_recall": mean_of(recall_values),
        "refusal": refusal_metrics([RefusalRow(items[r["id"]].answerable, r["refused"]) for r in ok]),
        "language_match": mean_of([1.0 if language_match(items[r["id"]].question, r["answer"]) else 0.0 for r in ok]),
        "by_category": by_category,
        "latency": _latency(ok),
        "usage": usage_summary(_calls(ok)),
        "answer_models": dict(models),
        "judge_models": dict(Counter(r["judge"].get("judge_model") for r in judged if r["judge"].get("judge_model"))),
        "fallback_rate": fallback_rate([r.get("model") for r in ok if not r["refused"]], primary_answer),
    }
