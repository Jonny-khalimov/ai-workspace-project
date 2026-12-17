"""Loads data/legal.json: every legal rule this feature follows, its source, and the code that
enforces it. The texts are data, so a lawyer can review one file. `reviewed_on` = the day the
articles were last compared with law.go.kr; the UI shows it."""

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

from core.career.schemas import Text

PATH = Path(__file__).parent / "data" / "legal.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LegalSource(_Strict):
    title: Text
    url: str


class LegalRule(_Strict):
    enforced_by: str
    articles: list[tuple[str, str]]  # (source id, article)
    text: Text


class Legal(_Strict):
    reviewed_on: date
    sources: dict[str, LegalSource]
    rules: dict[str, LegalRule]

    @model_validator(mode="after")
    def known_sources(self) -> "Legal":
        if unknown := {s for r in self.rules.values() for s, _ in r.articles} - set(self.sources):
            raise ValueError(f"unknown sources: {sorted(unknown)}")
        return self


@lru_cache
def get_legal() -> Legal:
    return Legal.model_validate(json.loads(PATH.read_text(encoding="utf-8")))
