"""Evaluation runner (Step 12).

    uv run python -m evals.run_eval --config exp1_retrieval_methods.yaml --dry-run
    uv run python -m evals.run_eval --config exp1_retrieval_methods.yaml [--limit 20]
    uv run python -m evals.run_eval --config exp1_retrieval_methods.yaml --resume     # continue the latest run
    uv run python -m evals.run_eval --smoke --offline    # CI gate (Step 14): fake LLM mode, no keys
    uv run python -m evals.run_eval --smoke              # the same 15 items with the real models (quota)

What a run does:
  1. loads the YAML config and the REVIEWED items of its dataset (--include-unreviewed for all),
  2. creates a throw-away eval organization (one team per ingestion config) and ingests the corpus,
  3. runs every item through search (retrieval mode) or the full answer service + LLM judge,
  4. writes results/<timestamp>_<config>/: config.json, items/<run>.jsonl (one record per item,
     appended as it goes, so --resume continues after a crash or a used-up daily quota),
     metrics.json, failures.json, summary.md,
  5. deletes the eval organization (also on errors and Ctrl-C).
Every LLM and embedding call goes through the disk cache (evals/cache.py): reruns are free.
Needs `supabase start`. Does not need the API server or the web app (ports 3000/8000 stay free).
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

import core.rag.service as rag_service
from app.config import get_settings
from core.db import create_pool
from core.llm.errors import LLMError
from core.rag.service import AnswerService
from core.llm.catalog import get_spec
from core.llm.chains import ModelRef
from evals.cache import CACHE_DIR, SMOKE_CACHE_DIR, DiskCache, EvalGateway, UsageLedger, make_gateway, provider_of
from evals.config import CONFIGS, ExperimentConfig, RunConfig, load_config
from evals.estimate import chain_first, estimate, format_estimates
from evals.eval_org import add_team, create_eval_org, delete_eval_org
from evals.failures import analyze
from evals.ingest import ingest
from evals.pipeline import EvalStore, ItemError, answer_config, judge_answer, make_searcher, run_answer, run_retrieval
from evals.schema import DATASETS, EvalItem, load_items, select
from evals.summarize import answer_metrics, retrieval_metrics

EVALS = Path(__file__).resolve().parent
RESULTS = EVALS / "results"
# A fixed canary in the answer prompt: the app uses a random one per request (Step 11), which
# would make every answer prompt unique and impossible to cache.
EVAL_CANARY = "CNRY-0000eval0000eval"
MAX_CONSECUTIVE_ERRORS = 3

logger = logging.getLogger("evals")


def items_path(out: Path, run: RunConfig) -> Path:
    return out / "items" / f"{run.name}.jsonl"


def read_records(path: Path) -> list[dict[str, Any]]:
    """Latest record per item id (a retried item replaces its earlier error)."""
    if not path.exists():
        return []
    latest: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            latest[record["id"]] = record
    return list(latest.values())


def append_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def done_ids(path: Path) -> set[str]:
    return {r["id"] for r in read_records(path) if not r.get("error")}


def resolve_out_dir(cfg: ExperimentConfig, resume: str | None) -> Path:
    if resume is None:
        return RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}_{cfg.name}"
    if resume != "latest":
        return Path(resume)
    candidates = sorted(RESULTS.glob(f"*_{cfg.name}"))
    if not candidates:
        raise SystemExit(f"--resume: no earlier results for config '{cfg.name}' in {RESULTS}")
    return candidates[-1]


def judge_chain(run: RunConfig, gateway: EvalGateway) -> list[str]:
    """The judge must not be the answer model when another one is available (self-preference bias)."""
    answer = gateway.chains["answer"][0].model
    wanted = run.models.as_chains().get("json") or [r.model for r in gateway.chains["json"]]
    others = [m for m in wanted if m != answer]
    if not others:
        logger.warning("judge = answer model (%s): no other judge model configured", answer)
    return others or wanted


def compute_metrics(cfg: ExperimentConfig, items: dict[str, EvalItem], out: Path) -> dict[str, Any]:
    settings = get_settings()
    metrics: dict[str, Any] = {}
    failures: dict[str, Any] = {}
    for run in cfg.runs:
        records = read_records(items_path(out, run))
        records = [r for r in records if r["id"] in items]
        if cfg.mode == "retrieval":
            metrics[run.name] = retrieval_metrics(items, records, k=run.search.top_k, thresholds=cfg.thresholds,
                                                  primary_rerank=chain_first(settings, run, "rerank"))
        else:
            metrics[run.name] = answer_metrics(items, records, primary_answer=chain_first(settings, run, "answer"))
        failures[run.name] = analyze(items, records, cfg.mode)
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "failures.json").write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(summary_table(cfg, metrics), encoding="utf-8")
    return metrics


def _f(value: Any) -> str:
    return "-" if value is None else (f"{value:.3f}" if isinstance(value, float) else str(value))


def summary_table(cfg: ExperimentConfig, metrics: dict[str, Any]) -> str:
    if cfg.mode == "retrieval":
        head = "| run | n | hit@1 | hit@3 | hit@5 | MRR | recall@5 | refusal acc. | false refusal | p50 ms | p95 ms | errors |"
        rows = []
        for name, m in metrics.items():
            r, ref = m["retrieval"], m["refusal"] or {}
            rows.append(f"| {name} | {r['n']} | {_f(r['hit@1'])} | {_f(r['hit@3'])} | {_f(r.get('hit@5'))} | "
                        f"{_f(r['mrr'])} | {_f(r.get('recall@5'))} | {_f(ref.get('refusal_accuracy'))} | "
                        f"{_f(ref.get('false_refusal_rate'))} | {_f(m['latency']['p50_ms'])} | "
                        f"{_f(m['latency']['p95_ms'])} | {m['errors']} |")
    else:
        head = ("| run | n | correct (facts) | correct (judge) | faithful | cit. precision | cit. recall | "
                "refusal acc. | false refusal | lang | p50 ms | p95 ms | cost $ | errors |")
        rows = []
        for name, m in metrics.items():
            ref = m["refusal"]
            rows.append(f"| {name} | {m['items']} | {_f(m['correctness_key_facts'])} | {_f(m['correctness_judge'])} | "
                        f"{_f(m['faithfulness'])} | {_f(m['citation_precision'])} | {_f(m['citation_recall'])} | "
                        f"{_f(ref['refusal_accuracy'])} | {_f(ref['false_refusal_rate'])} | {_f(m['language_match'])} | "
                        f"{_f(m['latency']['p50_ms'])} | {_f(m['latency']['p95_ms'])} | "
                        f"{m['usage']['estimated_cost_usd']:.4f} | {m['errors']} |")
    sep = "|" + "|".join("---" for _ in head.strip("|").split("|")) + "|"
    return "\n".join([f"## {cfg.name}", "", head, sep, *rows, ""])


async def run_experiment(cfg: ExperimentConfig, items: list[EvalItem], out: Path, cache: DiskCache,
                         ledger: UsageLedger, *, offline: bool) -> bool:
    """Returns False if the run stopped early (quota / repeated errors): resume later."""
    settings = get_settings()
    pool = create_pool(settings.database_url)
    await pool.open()
    rag_service.new_canary = lambda: EVAL_CANARY  # type: ignore[attr-defined]
    org = await create_eval_org(pool, settings, cfg.name)
    print(f"eval organization created (deleted again at the end): {org.org_id}")
    completed = True
    try:
        # ---- ingestion: one team per distinct ingestion config
        for key, ing in cfg.ingestions().items():
            team_id = await add_team(pool, org, key, key)
            gateway = make_gateway(settings, cache, ledger, embedding_model=ing.embedding_model, offline=offline)
            try:
                started = time.perf_counter()
                stats = await ingest(pool, gateway, org.org_id, team_id, org.user_id, ing)
            except LLMError as err:
                print(f"STOPPED during ingestion ({key}): {err}")
                return False
            finally:
                await gateway.aclose()
            print(f"ingested {stats.documents} documents, {stats.chunks} chunks into team {key} "
                  f"({time.perf_counter() - started:.1f}s; cache hits {cache.hits}, misses {cache.misses})")

        # ---- runs
        for run in cfg.runs:
            gateway = make_gateway(settings, cache, ledger, chains=run.models.as_chains(),
                                   embedding_model=run.ingestion.embedding_model, offline=offline)
            if cfg.mode == "answer":
                gateway.chains["json"] = [ModelRef(provider_of(m), m, get_spec(m)) for m in judge_chain(run, gateway)]
            searcher = make_searcher(pool, gateway, run.search)
            service = AnswerService(gateway, searcher, store := EvalStore(), None, answer_config(run))
            path = items_path(out, run)
            skip = done_ids(path)
            todo = [i for i in (items[: run.limit] if run.limit else items) if i.id not in skip]
            team_id = org.teams[run.ingestion.key()]
            print(f"\n[{run.name}] {len(todo)} to do, {len(skip)} already done")
            errors_in_a_row = 0
            try:
                for n, item in enumerate(todo, start=1):
                    try:
                        if cfg.mode == "retrieval":
                            record = await run_retrieval(searcher, org.claims, team_id, item, run)
                        else:
                            record = await run_answer(service, store, pool, org.claims, team_id, item)
                            record["judge"] = await judge_answer(gateway, item, record)
                        record = {"id": item.id, **record}
                        errors_in_a_row = 0
                    except ItemError as err:
                        record = {"id": item.id, "error": str(err)[:500]}
                        errors_in_a_row += 1
                        print(f"  {item.id} ERROR {str(err)[:160]}")
                        if err.quota or errors_in_a_row >= MAX_CONSECUTIVE_ERRORS:
                            append_record(path, record)
                            completed = False
                            print("  STOPPED: " + ("a daily free quota is used up." if err.quota else
                                                   f"{MAX_CONSECUTIVE_ERRORS} errors in a row."))
                            break
                    append_record(path, record)
                    if n % 10 == 0 or n == len(todo):
                        print(f"  {n}/{len(todo)} (cache hits {cache.hits}, misses {cache.misses})")
            finally:
                await gateway.aclose()
            if not completed:
                break
    finally:
        await delete_eval_org(pool, org)
        await pool.close()
        print("eval organization deleted")
    return completed


def check_smoke(metrics: dict[str, Any], thresholds_file: Path) -> bool:
    thresholds = yaml.safe_load(thresholds_file.read_text(encoding="utf-8"))
    ok = True
    for name, m in metrics.items():
        for metric, minimum in thresholds["min"].items():
            value = m["retrieval"].get(metric)
            passed = value is not None and value >= minimum
            ok &= passed
            print(f"  {'PASS' if passed else 'FAIL'} {name} {metric} = {_f(value)} (min {minimum})")
        if m["errors"]:
            ok = False
            print(f"  FAIL {name}: {m['errors']} item errors")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="YAML file in evals/configs/ (or a path)")
    parser.add_argument("--smoke", action="store_true",
                        help="CI smoke eval: configs/smoke.yaml (with --offline: fake LLM mode, no keys)")
    parser.add_argument("--offline", action="store_true", help="cache only; a cache miss is an error (no API calls)")
    parser.add_argument("--dry-run", action="store_true", help="print estimated calls per model vs. daily limits")
    parser.add_argument("--limit", type=int, help="only the first N items")
    parser.add_argument("--resume", nargs="?", const="latest", help="continue the latest (or the given) results dir")
    parser.add_argument("--include-unreviewed", action="store_true", help="also use items not yet reviewed")
    parser.add_argument("--metrics-only", metavar="DIR", help="recompute metrics from a results dir (no calls)")
    parser.add_argument("--langfuse", action="store_true", help="upload dataset + this run to Langfuse afterwards")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")

    if args.smoke:
        cfg = load_config(CONFIGS / "smoke.yaml")
        cache_root = SMOKE_CACHE_DIR
        if args.offline:
            # Step 14: CI has no API keys and no committed cache. The deterministic FakeProvider
            # (LLM_MODE=fake) answers every call, so this gate checks the RETRIEVAL PIPELINE
            # (parsing, chunking, Kiwi, hybrid search, fusion, rerank plumbing), not model quality.
            os.environ["LLM_MODE"] = "fake"
            get_settings.cache_clear()
            print("smoke --offline: fake LLM mode (deterministic, no API calls)")
    elif args.config:
        cfg = load_config(args.config)
        cache_root = CACHE_DIR
    elif args.metrics_only:
        cfg = ExperimentConfig.model_validate(json.loads((Path(args.metrics_only) / "config.json").read_text()))
        cache_root = CACHE_DIR
    else:
        parser.error("give --config, --smoke or --metrics-only")
    all_items = load_items(DATASETS / f"{cfg.dataset}.jsonl")
    items = select(all_items, include_unreviewed=args.include_unreviewed, limit=args.limit)
    if cfg.categories:
        items = [i for i in items if i.category in cfg.categories]
    if not items:
        raise SystemExit(f"No items to run in {cfg.dataset}.jsonl: are any marked \"reviewed\": true? "
                         "(or use --include-unreviewed)")
    by_id = {i.id: i for i in items}
    cache, ledger = DiskCache(cache_root), UsageLedger(cache_root)

    if args.metrics_only:
        metrics = compute_metrics(cfg, by_id, Path(args.metrics_only))
        print(summary_table(cfg, metrics))
        return

    if args.dry_run:
        print(f"{cfg.name}: {len(items)} items × {len(cfg.runs)} runs, mode={cfg.mode}\n")
        print(format_estimates(estimate(cfg, items, get_settings(), cache), ledger))
        return

    out = resolve_out_dir(cfg, args.resume)
    out.mkdir(parents=True, exist_ok=True)
    (out / "config.json").write_text(cfg.model_dump_json(indent=2, by_alias=True), encoding="utf-8")
    print(f"{cfg.name}: {len(items)} items × {len(cfg.runs)} runs -> {out.relative_to(EVALS.parent)}")
    try:
        completed = asyncio.run(run_experiment(cfg, items, out, cache, ledger, offline=args.offline))
    except KeyboardInterrupt:
        print("\ninterrupted: continue with --resume")
        sys.exit(130)
    metrics = compute_metrics(cfg, by_id, out)
    print("\n" + summary_table(cfg, metrics))
    print(f"LLM/embedding cache: {cache.hits} hits, {cache.misses} misses")
    if not completed:
        print("Run stopped early. Continue later with:\n"
              f"  uv run python -m evals.run_eval --config {args.config or 'smoke'} --resume {out}\n"
              "Gemini daily quotas reset at midnight Pacific time (17:00 KST).")
    if args.langfuse:
        from evals.langfuse_upload import upload

        upload(out)
    if args.smoke:
        ok = completed and check_smoke(metrics, CONFIGS / "smoke_thresholds.yaml")
        sys.exit(0 if ok else 1)
    sys.exit(0 if completed else 2)


if __name__ == "__main__":
    main()
