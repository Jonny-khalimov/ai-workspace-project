"""Upload the test set to Langfuse Datasets and record an evaluation run as a dataset run with scores.

    uv run python -m evals.langfuse_upload evals/results/<timestamp>_<config>

Nothing is re-computed: the "task" just returns the saved record of each item, and the
evaluators return the scores we already computed (hit@5, MRR, correctness, faithfulness, ...).
So uploading costs no LLM quota, and runs can be compared side by side in the Langfuse UI
(Datasets -> ai-workspace-main -> Runs). Without LANGFUSE_* keys it prints a note and skips.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from app.config import get_settings
from evals.config import ExperimentConfig
from evals.metrics.answers import CitedSource, citation_recall
from evals.metrics.retrieval import hit_at, reciprocal_rank
from evals.run_eval import items_path, read_records
from evals.schema import DATASETS, EvalItem, load_items


def item_scores(item: EvalItem, record: dict[str, Any], mode: str) -> dict[str, float]:
    """The per-item scores we send (only those that exist for this item)."""
    scores: dict[str, float] = {}
    if mode == "retrieval":
        if item.answerable:
            rank = record.get("first_hit_rank")
            scores.update({"hit@1": hit_at(rank, 1), "hit@5": hit_at(rank, 5), "mrr": reciprocal_rank(rank, 5)})
        if record.get("reranked"):
            scores["correct_refusal_decision"] = float((not record["has_relevant_results"]) != item.answerable)
    else:
        judge = record.get("judge") or {}
        if judge.get("correctness") is not None:
            scores["correctness"] = float(judge["correctness"])
        if judge.get("faithfulness") is not None:
            scores["faithfulness"] = float(judge["faithfulness"])
        supported = judge.get("citation_supported") or []
        if supported:
            scores["citation_precision"] = sum(supported) / len(supported)
        if item.answerable and not record["refused"]:
            recall = citation_recall([CitedSource(c["n"], c["title"], c["heading_path"]) for c in record["citations"]],
                                     item.gold_sources)
            if recall is not None:
                scores["citation_recall"] = recall
        scores["correct_refusal_decision"] = float(record["refused"] != item.answerable)
    if record.get("latency_ms") is not None:
        scores["latency_ms"] = float(record["latency_ms"])
    return scores


def upload(out: Path) -> None:
    settings = get_settings()
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        print("Langfuse keys are not set: skipping the Langfuse upload.")
        return
    from langfuse import Evaluation, Langfuse

    cfg = ExperimentConfig.model_validate(json.loads((out / "config.json").read_text(encoding="utf-8")))
    items = {i.id: i for i in load_items(DATASETS / f"{cfg.dataset}.jsonl")}
    client = Langfuse(public_key=settings.langfuse_public_key.get_secret_value(),
                      secret_key=settings.langfuse_secret_key.get_secret_value(), base_url=settings.langfuse_host)
    name = f"ai-workspace-{cfg.dataset}"
    try:
        client.get_dataset(name)
    except Exception:  # noqa: BLE001  (not found: create it)
        client.create_dataset(name=name, description="Step 12 test set: (주)한빛테크 demo corpus questions")
    for item in items.values():
        client.create_dataset_item(  # same id = upsert, so re-uploading is safe
            dataset_name=name, id=f"{name}-{item.id}",
            input={"question": item.question, "history": [m.model_dump() for m in item.history]},
            expected_output={"gold_sources": [g.model_dump() for g in item.gold_sources], "key_facts": item.key_facts,
                             "expected_behavior": item.expected_behavior},
            metadata={"id": item.id, "category": item.category, "language": item.language,
                      "reviewed": item.reviewed},
        )
    dataset = client.get_dataset(name)
    for run in cfg.runs:
        records = {r["id"]: r for r in read_records(items_path(out, run)) if not r.get("error")}
        data = [d for d in dataset.items if (d.metadata or {}).get("id") in records]
        if not data:
            continue

        def task(*, item: Any, records: dict[str, Any] = records, **_: Any) -> dict[str, Any]:
            record = records[item.metadata["id"]]
            keep = ("answer", "status", "first_hit_rank", "has_relevant_results", "standalone_query", "model")
            return {k: record[k] for k in keep if k in record} | {"top": record.get("results", [])[:5]}

        def evaluator(*, metadata: dict[str, Any] | None, records: dict[str, Any] = records, **_: Any) -> list[Any]:
            item_id = (metadata or {})["id"]
            return [Evaluation(name=k, value=v) for k, v in item_scores(items[item_id], records[item_id], cfg.mode).items()]

        client.run_experiment(name=cfg.name, run_name=f"{out.name}/{run.name}", description=cfg.description,
                              data=data, task=task, evaluators=[evaluator], max_concurrency=4,
                              metadata={"config": cfg.name, "run": run.name, "mode": cfg.mode})
        print(f"Langfuse: uploaded run {out.name}/{run.name} ({len(data)} items)")
    client.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results_dir", type=Path)
    upload(parser.parse_args().results_dir)


if __name__ == "__main__":
    main()
