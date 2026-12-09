"""--dry-run: how many API calls a config would make, per provider/model, vs. the free daily limits.

Document embeddings are counted EXACTLY (we can chunk offline and look each text up in the cache).
LLM calls are counted per (run, question), minus calls that several runs share through the cache
(e.g. the same rewrite for the same question). Not-found answers skip the answer call.

Two numbers per row:
  requests  expected: one request per call, on the first model of its chain.
  worst     every request that MAY be sent: each model of the chain tried (fallback), each try
            retried once on 429/5xx (max_attempts), and JSON tasks (rewrite, rerank, judge) sent a
            second time when the first reply is invalid JSON ("repair"). A request that times out
            still counts against the provider's daily limit, so it is counted too.
Observed 2026-12-09 (dataset generation, 11 planned calls): 16 requests on gemini-3.8-flash
(timeouts + one cut-off reply that was repaired) and 2 on its fallback, i.e. ~1.6x planned.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from app.config import Settings
from core.llm.catalog import get_spec
from core.llm.chains import GEMINI, GROQ, build_chains
from core.retrieval.query import find_refs, should_rewrite
from core.tokens import estimate_tokens
from evals.cache import DiskCache, UsageLedger, cache_key, provider_of
from evals.config import ExperimentConfig, RunConfig
from evals.ingest import embedding_texts
from evals.schema import EvalItem

# Rough tokens per call (in + out), measured on earlier runs of this project.
TOKENS = {"rewrite": 550, "query_embed": 25, "rerank": 4200, "answer": 2900, "judge": 3500}
JSON_TASKS = {"rewrite", "rerank", "judge"}  # sent through generate_json: may need a repair request


@dataclass
class Estimate:
    provider: str
    model: str
    task: str
    requests: int
    tokens: int
    worst: int = 0  # every request that may be sent (retries, JSON repair, fallback models)


def chain_models(settings: Settings, run: RunConfig, task: str) -> list[str]:
    override = run.models.as_chains().get(task)
    if override:
        return list(override)
    chains = build_chains({GEMINI: settings.gemini_model, GROQ: settings.groq_model if settings.groq_api_key else []})
    chain = chains.get(task)  # type: ignore[call-overload]
    return [ref.model for ref in chain] if chain else ["?"]


def chain_first(settings: Settings, run: RunConfig, task: str) -> str:
    return chain_models(settings, run, task)[0]


def _needs_rewrite(item: EvalItem, run: RunConfig, specific_chars: int = 40) -> bool:
    if run.search.rewrite == "off":
        return False
    if run.search.rewrite == "on":
        return True
    return should_rewrite(item.question, find_refs(item.question), item.history, specific_chars)


def estimate(cfg: ExperimentConfig, items: Sequence[EvalItem], settings: Settings, cache: DiskCache) -> list[Estimate]:
    counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])  # (model, task) -> [req, tok, worst]

    def add(model: str, task: str, requests: int, tokens: int) -> None:
        counts[(model, task)][0] += requests
        counts[(model, task)][1] += tokens
        counts[(model, task)][2] += requests * settings.llm_max_attempts  # embeddings: retries only

    def add_call(models: Sequence[str], task: str) -> None:
        """One LLM call: expected on the first model; worst case on every model of the chain."""
        counts[(models[0], task)][0] += 1
        counts[(models[0], task)][1] += TOKENS[task]
        per_model = settings.llm_max_attempts * (2 if task in JSON_TASKS else 1)
        for model in models:
            counts[(model, task)][2] += per_model

    # 1. document embeddings, exact: per ingestion, the texts not in the cache yet.
    for ing in cfg.ingestions().values():
        texts = embedding_texts(ing)
        missing = [t for t in texts if not cache.contains(
            ing.embedding_model, cache_key(ing.embedding_model, {"op": "embed", "task": "document",
                                                                 "dim": settings.embedding_dim, "text": t}))]
        tpm = get_spec(ing.embedding_model).tokens_per_minute or 10**9
        tokens = sum(estimate_tokens(t) for t in missing)
        requests = max(math.ceil(len(missing) / 100), math.ceil(tokens / tpm)) if missing else 0
        add(ing.embedding_model, "embed (documents)", requests, tokens)

    # 2. per question. Shared work is counted once (same cache key in every run).
    seen: set[tuple[object, ...]] = set()
    for run in cfg.runs:
        run_items = list(items)[: run.limit] if run.limit else list(items)
        for item in run_items:
            history = tuple((m.role, m.content) for m in item.history)
            rewrites = _needs_rewrite(item, run)
            if rewrites and ("rewrite", item.question, history) not in seen:
                seen.add(("rewrite", item.question, history))
                add_call(chain_models(settings, run, "fast"), "rewrite")
            if run.search.mode != "keyword":
                key = ("embed", run.ingestion.embedding_model, item.question, history, rewrites)
                if key not in seen:
                    seen.add(key)
                    add(run.ingestion.embedding_model, "embed (queries)", 1, TOKENS["query_embed"])
            if run.search.rerank:
                key = ("rerank", run.ingestion.key(), run.search.mode, run.search.rewrite, run.search.rerank_candidates,
                       item.question, history)
                if key not in seen:
                    seen.add(key)
                    add_call(chain_models(settings, run, "rerank"), "rerank")
            if cfg.mode == "answer":
                answer_chain = chain_models(settings, run, "answer")
                answer_model = answer_chain[0]
                key = ("answer", run.ingestion.key(), answer_model, run.search.model_dump_json(), item.id)
                if key not in seen:
                    seen.add(key)
                    add_call(answer_chain, "answer")
                    judge = [m for m in chain_models(settings, run, "json") if m != answer_model]
                    add_call(judge or ["?"], "judge")

    return [Estimate(provider_of(model), model, task, req, tok, worst)
            for (model, task), (req, tok, worst) in counts.items()]


def format_estimates(estimates: Sequence[Estimate], ledger: UsageLedger) -> str:
    by_model: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # model -> [expected, worst]
    for e in estimates:
        by_model[e.model][0] += e.requests
        by_model[e.model][1] += e.worst
    lines = [
        f"| {'provider':<8} | {'model':<36} | {'task':<18} | {'requests':>8} | {'worst':>6} | {'tokens':>9} |",
        f"|{'-' * 10}|{'-' * 38}|{'-' * 20}|{'-' * 10}|{'-' * 8}|{'-' * 11}|",
    ]
    for e in sorted(estimates, key=lambda e: (e.provider, e.model, e.task)):
        lines.append(f"| {e.provider:<8} | {e.model:<36} | {e.task:<18} | {e.requests:>8} | {e.worst:>6} | {e.tokens:>9,} |")
    lines += ["", "Per model vs. the free daily request limit (RPD; 95% used as the cap; Pacific-time day).",
              "worst = with every retry, JSON repair and fallback; a run stops at the cap and resumes the next day.",
              f"| {'model':<36} | {'needed':>6} | {'worst':>6} | {'RPD':>6} | {'used today':>10} | {'left today':>10} | days | days (worst) |",
              f"|{'-' * 38}|{'-' * 8}|{'-' * 8}|{'-' * 8}|{'-' * 12}|{'-' * 12}|------|--------------|"]
    for model, (needed, worst) in sorted(by_model.items()):
        rpd = get_spec(model).requests_per_day
        used = ledger.used(model)["requests"]
        left = ledger.remaining(model)
        cap = math.floor(rpd * 0.95) if rpd else None
        lines.append(f"| {model:<36} | {needed:>6} | {worst:>6} | {str(rpd or '∞'):>6} | {used:>10} | "
                     f"{str(left if left is not None else '∞'):>10} | {_days(needed, left, cap):>4} | {_days(worst, left, cap):>12} |")
    return "\n".join(lines)


def _days(needed: int, left: int | None, cap: int | None) -> str:
    if not needed:
        return "-"
    if left is None or needed <= left:
        return "1"
    return str(1 + math.ceil((needed - left) / cap)) if cap else "?"
