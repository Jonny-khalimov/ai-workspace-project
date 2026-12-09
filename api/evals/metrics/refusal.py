"""Refusal metrics: does the system say "not in the documents" at the right times?

refusal accuracy     share of NO-ANSWER questions where it refused (higher = better).
false-refusal rate   share of ANSWERABLE questions where it refused anyway (lower = better).

The two pull against each other: a higher relevance threshold refuses more often, which
raises refusal accuracy AND the false-refusal rate. `threshold_sweep` shows that trade-off.
"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RefusalRow:
    answerable: bool
    refused: bool


def refusal_metrics(rows: Sequence[RefusalRow]) -> dict[str, float | int | None]:
    no_answer = [r for r in rows if not r.answerable]
    answerable = [r for r in rows if r.answerable]
    return {
        "refusal_accuracy": round(sum(r.refused for r in no_answer) / len(no_answer), 4) if no_answer else None,
        "false_refusal_rate": round(sum(r.refused for r in answerable) / len(answerable), 4) if answerable else None,
        "n_no_answer": len(no_answer),
        "n_answerable": len(answerable),
    }


def refused_at(best_score: float | None, has_results: bool, threshold: float) -> bool:
    """Same rule as search: refuse when the best rerank score is below the threshold.
    No rerank score (reranking failed) = search cannot judge, so it does not refuse."""
    if not has_results:
        return True
    if best_score is None:
        return False
    return best_score < threshold


@dataclass(frozen=True)
class ScoredRow:
    answerable: bool
    best_score: float | None
    has_results: bool


def threshold_sweep(rows: Sequence[ScoredRow], thresholds: Sequence[float]) -> list[dict[str, float | int | None]]:
    """Refusal metrics for each threshold, computed from ONE run's rerank scores (no extra calls)."""
    return [
        {"threshold": t, **refusal_metrics([RefusalRow(r.answerable, refused_at(r.best_score, r.has_results, t))
                                            for r in rows])}
        for t in thresholds
    ]


def recommend_threshold(sweep: Sequence[dict[str, float | int | None]], max_false_refusal: float = 0.05) -> float | None:
    """The threshold with the best refusal accuracy whose false-refusal rate stays at or under
    `max_false_refusal` (refusing a real question hurts more than one 'not found' too few).
    Ties: the lower threshold (fewer false refusals)."""
    allowed = [s for s in sweep if (s["false_refusal_rate"] or 0) <= max_false_refusal]
    if not allowed:
        return None
    best = max(allowed, key=lambda s: ((s["refusal_accuracy"] or 0), -float(s["threshold"] or 0)))
    return float(best["threshold"]) if best["threshold"] is not None else None
