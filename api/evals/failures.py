"""Failure analysis: WHY did an item fail? One cause per failed item, checked in this order:

  false_refusal         answerable, but the system said "not in the documents"
  missed_refusal        no-answer item, but the system answered anyway
  retrieval_miss        no gold chunk even among the fused candidates (keyword + vector, before rerank)
  ranking               gold in the fused candidates but not in the top 5 (no reranker)
  rerank_wrong          gold in the candidates the reranker saw, but it was not put in the top 5
  version_confusion     a version-conflict item answered wrongly (mixed up v1 and v2)
  answer_wrong          the gold source was given to the model, but the answer is wrong
  wrong_language        answered in another language than the question
  missing_citation      correct answer, but the gold source is not cited or a citation does not support its sentence
"""

from collections import Counter
from collections.abc import Sequence
from typing import Any

from evals.metrics.answers import CitedSource, citation_recall, language_match
from evals.schema import EvalItem

CAUSES = ("false_refusal", "missed_refusal", "retrieval_miss", "ranking", "rerank_wrong", "version_confusion",
          "answer_wrong", "wrong_language", "missing_citation")


def _retrieval_cause(record: dict[str, Any], k: int = 5) -> str | None:
    if record.get("first_hit_rank") is not None and record["first_hit_rank"] <= k:
        return None
    in_candidates = any(r is not None for r in record.get("candidate_gold_ranks", []))
    if not in_candidates:
        return "retrieval_miss"
    return "rerank_wrong" if record.get("reranked") else "ranking"


def classify_retrieval(item: EvalItem, record: dict[str, Any]) -> str | None:
    """Retrieval-only runs: the failure cause, or None if the item passed."""
    refused = not record["has_relevant_results"] if record.get("reranked") else False
    if not item.answerable:
        return "missed_refusal" if record.get("reranked") and not refused else None
    if refused:
        return "false_refusal"
    return _retrieval_cause(record)


def classify_answer(item: EvalItem, record: dict[str, Any], retrieval: dict[str, Any] | None = None) -> str | None:
    """Answer runs. `retrieval` (optional) = the same item's record from a retrieval run with the
    same search settings, used to tell retrieval problems from answer problems."""
    judge = record.get("judge") or {}
    correct = (judge.get("correctness") or 0) >= 0.5
    if not item.answerable:
        return None if record["refused"] else "missed_refusal"
    if record["refused"]:
        return "false_refusal"
    gold_given = any(
        citation_recall([CitedSource(s["n"], s["title"], s["heading_path"])], item.gold_sources)
        for s in record.get("sources", [])
    )
    if not correct:
        if not gold_given:
            cause = _retrieval_cause(retrieval) if retrieval else None
            return cause or "retrieval_miss"
        if item.category == "version":
            return "version_confusion"
        return "answer_wrong"
    if not language_match(item.question, record["answer"]):
        return "wrong_language"
    recall = citation_recall([CitedSource(c["n"], c["title"], c["heading_path"]) for c in record["citations"]],
                             item.gold_sources)
    supported = judge.get("citation_supported") or []
    if (recall is not None and recall < 1.0) or (supported and not all(supported)):
        return "missing_citation"
    return None


def analyze(items: dict[str, EvalItem], records: Sequence[dict[str, Any]], mode: str,
            retrieval_by_id: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    failed: list[dict[str, Any]] = []
    for record in records:
        if record.get("error"):
            continue
        item = items[record["id"]]
        cause = (classify_retrieval(item, record) if mode == "retrieval"
                 else classify_answer(item, record, (retrieval_by_id or {}).get(item.id)))
        if cause:
            failed.append({"id": item.id, "category": item.category, "cause": cause, "question": item.question})
    counts = Counter(f["cause"] for f in failed)
    return {"counts": {c: counts.get(c, 0) for c in CAUSES if counts.get(c)}, "failed": failed}
