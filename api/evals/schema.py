"""The test set format (evals/datasets/*.jsonl): one JSON object per line.

Gold labels point at ARTICLES / SECTIONS (document title + "제10조" or a heading such as
"경조금"), never at chunk ids: chunk ids change every time a document is re-chunked, so
labels tied to them would break with every chunking experiment.
"""

import json
import random
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from core.retrieval.query import HistoryMessage

type Category = Literal[
    "simple", "paraphrase", "article_ref", "table", "multi_doc", "version", "follow_up", "english", "no_answer"
]
type Behavior = Literal["answer", "refuse"]

CATEGORIES: tuple[str, ...] = (
    "simple", "paraphrase", "article_ref", "table", "multi_doc", "version", "follow_up", "english", "no_answer"
)
# Planned counts per category (about 100 items in total).
TARGET_COUNTS: dict[str, int] = {
    "simple": 30, "paraphrase": 15, "article_ref": 8, "table": 10, "multi_doc": 8,
    "version": 5, "follow_up": 8, "english": 6, "no_answer": 10,
}

DATASETS = Path(__file__).resolve().parent / "datasets"


class GoldSource(BaseModel):
    """Where the answer is written: document title + article ("제10조", "부칙 제1조") or heading
    ("경조금", "3. 첫 주에 할 일"). An empty section means "anywhere in the document".
    "A|B" in `document` = either document counts (e.g. an article that is identical in both
    취업규칙 versions); the first one is the preferred (current) document."""

    document: str
    section: str = ""

    @property
    def documents(self) -> list[str]:
        return [d.strip() for d in self.document.split("|") if d.strip()]


class EvalItem(BaseModel):
    id: str
    category: Category
    question: str
    history: list[HistoryMessage] = Field(default_factory=list)
    language: Literal["ko", "en"] = "ko"
    gold_sources: list[GoldSource] = Field(default_factory=list)
    # Exact strings or numbers that a correct answer must contain. "A|B" = either form counts
    # (e.g. "1,000,000원|100만 원").
    key_facts: list[str] = Field(default_factory=list)
    expected_behavior: Behavior = "answer"
    notes: str = ""
    # Extra instruction for the LLM judge, for what string facts cannot check
    # (e.g. "the answer must say the spouse IS covered"). Shown to the judge only, never to the app.
    judge_note: str = ""
    # False only when the key facts describe something NOT written in the gold text on purpose
    # (e.g. "삭제" for an article removed in a later version). The corpus check then skips them.
    facts_in_gold: bool = True
    reviewed: bool = False

    @model_validator(mode="after")
    def consistent(self) -> "EvalItem":
        if self.expected_behavior == "refuse" and (self.gold_sources or self.key_facts):
            raise ValueError(f"{self.id}: a 'refuse' item must have no gold sources and no key facts")
        if self.expected_behavior == "answer" and not self.gold_sources:
            raise ValueError(f"{self.id}: an 'answer' item needs at least one gold source")
        if self.category == "follow_up" and not self.history:
            raise ValueError(f"{self.id}: a follow_up item needs history")
        return self

    @property
    def answerable(self) -> bool:
        return self.expected_behavior == "answer"


def load_items(path: Path) -> list[EvalItem]:
    items = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                items.append(EvalItem.model_validate_json(line))
            except ValueError as err:
                raise ValueError(f"{path.name} line {number}: {err}") from err
    ids = [i.id for i in items]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"{path.name}: duplicate ids {sorted(duplicates)}")
    return items


def select(items: Iterable[EvalItem], *, include_unreviewed: bool = False, limit: int | None = None) -> list[EvalItem]:
    """Runs use only reviewed items unless include_unreviewed. --limit keeps the file order."""
    chosen = [i for i in items if i.reviewed or include_unreviewed]
    return chosen[:limit] if limit else chosen


def save_items(path: Path, items: Iterable[EvalItem]) -> None:
    lines = [json.dumps(i.model_dump(mode="json"), ensure_ascii=False) for i in items]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def sample(items: list[EvalItem], n: int, seed: int = 12) -> list[EvalItem]:
    return random.Random(seed).sample(items, min(n, len(items)))  # noqa: S311  (picking review samples, not security)
