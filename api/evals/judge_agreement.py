"""Judge calibration: how often does the LLM judge agree with a human?

    uv run python -m evals.judge_agreement --create evals/results/<answer run dir>   # pick 15 answers to label
    (edit evals/datasets/human_labels.jsonl: set human_correct / human_faithful to true or false)
    uv run python -m evals.judge_agreement --score                                   # agreement report

The human file shows the question, the answer, the cited source texts and the reference facts,
but NOT the judge's verdict (so the human is not influenced). --score runs the judge on the same
15 answers (cached) and reports accuracy = share of answers where judge and human agree.
Judge "correct" = correctness >= 0.5; judge "faithful" = faithfulness >= 0.8 (or no claims).
"""

import argparse
import asyncio
import json
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.config import get_settings
from evals.cache import CACHE_DIR, DiskCache, UsageLedger, make_gateway
from evals.config import ExperimentConfig
from evals.pipeline import judge_answer
from evals.run_eval import items_path, read_records
from evals.schema import DATASETS, EvalItem, load_items

LABELS = DATASETS / "human_labels.jsonl"
FAITHFUL_AT = 0.8
LOW_AGREEMENT = 0.8


def agreement(pairs: Sequence[tuple[bool, bool]]) -> dict[str, Any]:
    """pairs = (human, judge). Accuracy plus the confusion counts (positive = 'correct'/'faithful')."""
    n = len(pairs)
    tp = sum(h and j for h, j in pairs)
    tn = sum(not h and not j for h, j in pairs)
    fp = sum(not h and j for h, j in pairs)  # the judge is too lenient
    fn = sum(h and not j for h, j in pairs)  # the judge is too strict
    accuracy = round((tp + tn) / n, 4) if n else None
    return {"n": n, "accuracy": accuracy, "judge_too_lenient": fp, "judge_too_strict": fn, "tp": tp, "tn": tn,
            "low": accuracy is not None and accuracy < LOW_AGREEMENT}


def create(results: Path, n: int = 15, seed: int = 7) -> None:
    cfg = ExperimentConfig.model_validate(json.loads((results / "config.json").read_text(encoding="utf-8")))
    items = {i.id: i for i in load_items(DATASETS / f"{cfg.dataset}.jsonl")}
    rows = []
    for run in cfg.runs:
        for r in read_records(items_path(results, run)):
            if not r.get("error") and not r.get("refused") and r["id"] in items:
                rows.append((run.name, r))
    picked = random.Random(seed).sample(rows, min(n, len(rows)))  # noqa: S311  (sampling, not security)
    with LABELS.open("w", encoding="utf-8") as f:
        for run_name, r in picked:
            item = items[r["id"]]
            f.write(json.dumps({
                "label_id": f"{run_name}:{item.id}", "item_id": item.id, "run": run_name, "results": str(results),
                "question": item.question, "history": [m.model_dump() for m in item.history],
                "reference_facts": item.key_facts, "answer": r["answer"], "answer_model": r.get("model"),
                "citations": r["citations"],
                "human_correct": None, "human_faithful": None, "human_note": "",
            }, ensure_ascii=False) + "\n")
    print(f"wrote {LABELS} with {len(picked)} answers: label human_correct / human_faithful (true/false).")


async def score() -> dict[str, Any]:
    rows = [json.loads(line) for line in LABELS.read_text(encoding="utf-8").splitlines() if line.strip()]
    unlabeled = [r["label_id"] for r in rows if r["human_correct"] is None or r["human_faithful"] is None]
    if unlabeled:
        raise SystemExit(f"Not labeled yet: {unlabeled}")
    items: dict[str, EvalItem] = {i.id: i for i in load_items(DATASETS / "main.jsonl")}
    settings = get_settings()
    correct_pairs, faithful_pairs, details = [], [], []
    for row in rows:
        cfg = ExperimentConfig.model_validate(json.loads((Path(row["results"]) / "config.json").read_text()))
        run = next(r for r in cfg.runs if r.name == row["run"])
        record = next(r for r in read_records(items_path(Path(row["results"]), run)) if r["id"] == row["item_id"])
        # Same judge chain as the run (cached: usually no new calls).
        chains = {"json": [m for m in run.models.as_chains().get("json", []) if m != record.get("model")]}
        gateway = make_gateway(settings, DiskCache(CACHE_DIR), UsageLedger(CACHE_DIR),
                               chains=chains if chains["json"] else None)
        try:
            judged = await judge_answer(gateway, items[row["item_id"]], record)
        finally:
            await gateway.aclose()
        judge_correct = (judged.get("correctness") or 0) >= 0.5
        faithfulness = judged.get("faithfulness")
        judge_faithful = faithfulness is None or faithfulness >= FAITHFUL_AT
        correct_pairs.append((bool(row["human_correct"]), judge_correct))
        faithful_pairs.append((bool(row["human_faithful"]), judge_faithful))
        details.append({"label_id": row["label_id"], "human": [row["human_correct"], row["human_faithful"]],
                        "judge": [judged.get("correctness"), faithfulness], "judge_model": judged.get("judge_model")})
    report = {"correctness": agreement(correct_pairs), "faithfulness": agreement(faithful_pairs), "items": details}
    (DATASETS / "judge_agreement.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--create", type=Path, metavar="RESULTS_DIR")
    parser.add_argument("--score", action="store_true")
    args = parser.parse_args()
    if args.create:
        create(args.create)
    elif args.score:
        report = asyncio.run(score())
        for name in ("correctness", "faithfulness"):
            a = report[name]
            print(f"{name}: agreement {a['accuracy']} on {a['n']} answers (judge too lenient {a['judge_too_lenient']}, "
                  f"too strict {a['judge_too_strict']})" + ("  <- LOW: read the disagreements" if a["low"] else ""))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
