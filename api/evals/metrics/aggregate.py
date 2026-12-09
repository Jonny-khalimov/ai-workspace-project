"""Run-level numbers: latency percentiles, tokens, estimated cost, models used, fallback rate."""

import math
from collections import Counter
from collections.abc import Sequence


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0-100): p50 of [1,2,3,4] = 2, p95 = 4."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def mean_of(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 4) if present else None


def usage_summary(calls: Sequence[dict[str, object]]) -> dict[str, object]:
    """`calls` = every LLM/embedding call record of a run (cached ones included, with their
    ORIGINAL tokens, so a cached rerun reports the same usage as the first run)."""
    by_model: Counter[str] = Counter()
    tokens_in = tokens_out = 0
    cost = 0.0
    live = 0
    for call in calls:
        by_model[f"{call['op']}:{call['model']}"] += 1
        tokens_in += int(call.get("tokens_in", 0) or 0)  # type: ignore[call-overload]
        tokens_out += int(call.get("tokens_out", 0) or 0)  # type: ignore[call-overload]
        cost += float(call.get("cost_usd", 0.0) or 0.0)  # type: ignore[arg-type]
        live += 0 if call.get("cached") else 1
    return {
        "calls": len(calls),
        "live_calls": live,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "estimated_cost_usd": round(cost, 6),
        "calls_by_model": dict(sorted(by_model.items())),
    }


def fallback_rate(models_used: Sequence[str | None], primary: str | None) -> float | None:
    """Share of calls NOT served by the chain's first model."""
    used = [m for m in models_used if m]
    if not used or primary is None:
        return None
    return round(sum(m != primary for m in used) / len(used), 4)
