"""An opening and an applicant -> the score. Fixed rules only, shared by upload, re-score and worker."""

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.career.matching import Weights, match, normalize_skills
from core.career.privacy import mask_text, mentions_protected
from core.career.schemas import Line, MatchResult, Posting, Requirement

SEOUL = ZoneInfo("Asia/Seoul")


class ProtectedCriterionError(Exception):
    """A criterion names age, sex, marital status ...: it must not become part of a score."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def tidy_criteria(criteria: list[Requirement]) -> list[Requirement]:
    """What HR typed, made safe for scoring: normal skill names, new ids, no protected attributes."""
    tidy = []
    for n, c in enumerate(criteria, start=1):
        if mentions_protected(" ".join([c.text, *c.skills])):
            raise ProtectedCriterionError(c.text)
        skills = [s for s in normalize_skills(c.skills) if 1 <= len(s) <= 40]
        tidy.append(c.model_copy(update={"id": f"r{n}", "skills": skills, "aliases": {s: a for s, a in c.aliases.items() if s in skills}}))
    return tidy


def as_posting(opening: dict[str, Any]) -> Posting:
    """The shape that the shared engine works with."""
    description = [line.strip() for line in mask_text(opening["description"]).splitlines() if line.strip()]
    return Posting(title=opening["title"], duties=[line[:300] for line in description[:20]],
                   requirements=[Requirement.model_validate(c) for c in opening["criteria"]],
                   min_years=opening["min_years"], education=opening["education"])


def counted_until(created_at: datetime) -> date:
    """"2023.01 ~ 현재" is counted until the day the opening was made, for EVERY applicant: an upload two
    weeks later must not give two more weeks of experience."""
    return created_at.astimezone(SEOUL).date()


def score(opening: dict[str, Any], lines: list[Line], weights: Weights, rating: float | None = None) -> MatchResult:
    """`rating`: the portfolio score from the rules (1-5). It counts only if HR gave it a weight, and
    applicants without a portfolio are scored on the other parts."""
    posting = as_posting(opening)
    share = opening["portfolio_weight"]
    return match(posting.requirements, lines, min_years=posting.min_years, education=posting.education,
                 today=counted_until(opening["created_at"]), weights=weights,
                 portfolio=(rating, share) if rating is not None and share > 0 else None)
