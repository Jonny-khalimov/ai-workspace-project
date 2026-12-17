"""Loads the reviewed checklist (data/checklist.json): every text, legal source and clause pattern.

The texts are data, not code, so a lawyer could review one file. `reviewed_on` says when the
sources were last compared with the official pages; the report shows that date."""

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from apps.lease.schemas import Status, Text

PATH = Path(__file__).parent / "data" / "checklist.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceEntry(_Strict):
    title: Text
    url: str


class CheckEntry(_Strict):
    group: Literal["price", "registry", "contract", "clauses"]
    title: Text
    why: Text
    action: dict[Status, Text]
    sources: list[str]


class ClauseRule(_Strict):
    """A protective clause is present when ONE clause matches ALL patterns."""

    check: str
    when: Literal["always", "mortgage"]
    all_of: list[re.Pattern[str]]


class HarmfulRule(_Strict):
    status: Literal["caution", "high"]
    pattern: re.Pattern[str]
    label: Text


class StepEntry(_Strict):
    text: Text
    sources: list[str]


class Checklist(_Strict):
    reviewed_on: date
    disclaimer: Text
    sources: dict[str, SourceEntry]
    checks: dict[str, CheckEntry]
    clause_rules: list[ClauseRule]
    harmful_rules: list[HarmfulRule]
    next_steps: list[StepEntry]

    @model_validator(mode="after")
    def known_ids(self) -> "Checklist":
        used = {s for c in self.checks.values() for s in c.sources} | {s for n in self.next_steps for s in n.sources}
        if unknown := used - set(self.sources):
            raise ValueError(f"unknown sources: {sorted(unknown)}")
        if missing := {r.check for r in self.clause_rules} - set(self.checks):
            raise ValueError(f"unknown checks: {sorted(missing)}")
        return self


@lru_cache
def get_checklist() -> Checklist:
    return Checklist.model_validate(json.loads(PATH.read_text(encoding="utf-8")))
