"""Retrieval metrics. All take the ranked results of ONE question (rank 1 = best).

hit@k     1 if at least one gold chunk is in the top k, else 0.
MRR       1 / rank of the first gold chunk (0 if none in the list). "Mean" = averaged over questions.
recall@k  share of the question's gold sources found in the top k. For a multi-document question
          with 2 gold sources, finding only one gives 0.5. all_found@k = 1 only if all were found.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from evals.gold import matching_gold
from evals.schema import GoldSource


@dataclass(frozen=True)
class Retrieved:
    document_title: str
    heading_path: list[str]


def gold_ranks(results: Sequence[Retrieved], golds: Sequence[GoldSource]) -> list[int | None]:
    """For each gold source: the rank (1-based) of the first result that matches it, or None."""
    ranks: list[int | None] = [None] * len(golds)
    for rank, result in enumerate(results, start=1):
        for i in matching_gold(result.document_title, result.heading_path, golds):
            if ranks[i] is None:
                ranks[i] = rank
    return ranks


def first_hit_rank(ranks: Sequence[int | None]) -> int | None:
    found = [r for r in ranks if r is not None]
    return min(found) if found else None


def hit_at(rank: int | None, k: int) -> float:
    return 1.0 if rank is not None and rank <= k else 0.0


def reciprocal_rank(rank: int | None, k: int | None = None) -> float:
    if rank is None or (k is not None and rank > k):
        return 0.0
    return 1.0 / rank


def recall_at(ranks: Sequence[int | None], k: int) -> float:
    if not ranks:
        return 0.0
    return sum(1 for r in ranks if r is not None and r <= k) / len(ranks)


def all_found_at(ranks: Sequence[int | None], k: int) -> float:
    return 1.0 if ranks and all(r is not None and r <= k for r in ranks) else 0.0


def mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def summarize(per_item_ranks: Sequence[Sequence[int | None]], k: int = 5) -> dict[str, float | int | None]:
    """Averages over answerable questions. `per_item_ranks[i]` = gold_ranks(...) of question i."""
    firsts = [first_hit_rank(r) for r in per_item_ranks]
    multi = [r for r in per_item_ranks if len(r) > 1]
    return {
        "n": len(per_item_ranks),
        "hit@1": mean([hit_at(f, 1) for f in firsts]),
        "hit@3": mean([hit_at(f, 3) for f in firsts]),
        f"hit@{k}": mean([hit_at(f, k) for f in firsts]),
        "mrr": mean([reciprocal_rank(f, k) for f in firsts]),
        f"recall@{k}": mean([recall_at(r, k) for r in per_item_ranks]),
        f"all_found@{k}_multi": mean([all_found_at(r, k) for r in multi]),
        "n_multi": len(multi),
    }
