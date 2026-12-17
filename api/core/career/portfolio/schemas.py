"""Data shapes of the portfolio review."""

from typing import Literal

from pydantic import BaseModel, Field

from core.career.schemas import Evidence, Text

type Kind = Literal["repo", "site", "pdf"]
type SignalId = Literal["readme", "setup", "screenshots", "tech_stack", "tests", "ci", "demo", "license", "activity", "docs",
                        "links", "text", "pages"]
type SignalStatus = Literal["good", "partial", "missing", "unknown"]
type Criterion = Literal["impact", "depth", "relevance", "documentation", "completeness", "ownership"]
CRITERIA: tuple[Criterion, ...] = ("impact", "depth", "relevance", "documentation", "completeness", "ownership")

CRITERION_LABELS: dict[Criterion, Text] = {
    "impact": Text(ko="문제와 성과", en="Problem and impact"),
    "depth": Text(ko="기술적 깊이와 품질", en="Technical depth and quality"),
    "relevance": Text(ko="목표 직무와의 관련성", en="Relevance to the job"),
    "documentation": Text(ko="문서와 전달력", en="Documentation and presentation"),
    "completeness": Text(ko="완성도", en="Completeness and polish"),
    "ownership": Text(ko="본인의 기여", en="Ownership"),
}
LIMIT_NOTE = Text(
    ko="코드와 문서를 읽기만 했고, 실행하지는 않았습니다. 공개된 일부 파일만 보았으며 사람의 검토를 대신하지 않습니다.",
    en="The code was read, not executed. Only some public files were read, and this does not replace a review by a person.",
)


class Signal(BaseModel):
    """Something that code can check. No AI."""

    id: SignalId
    status: SignalStatus
    note: Text
    evidence: list[Evidence] = Field(default_factory=list)


class RubricScore(BaseModel):
    criterion: Criterion
    score: int = Field(ge=1, le=5)
    comment: Text
    evidence: list[Evidence] = Field(default_factory=list)
    by_ai: bool  # False = decided by the signals alone


class Point(BaseModel):
    text: Text
    evidence: list[Evidence] = Field(default_factory=list)


class ProjectReview(BaseModel):
    id: str  # "repo1", "site1", "pdf1"
    kind: Kind
    title: str
    url: str | None = None  # hidden in blind mode: the address often holds a name
    languages: list[str] = Field(default_factory=list)
    stars: int | None = None  # shown, never scored
    signals: list[Signal] = Field(default_factory=list)
    scores: list[RubricScore] = Field(default_factory=list)


class Coverage(BaseModel):
    label: str
    status: Literal["read", "partial", "skipped"]
    reason: Text


class PortfolioReview(BaseModel):
    projects: list[ProjectReview] = Field(default_factory=list)
    summary: Text
    strengths: list[Point] = Field(default_factory=list)
    improvements: list[Point] = Field(default_factory=list)
    recommendations: list[Point] = Field(default_factory=list)
    coverage: list[Coverage] = Field(default_factory=list)
    limit_note: Text = LIMIT_NOTE
    # Average of the scores that code gives from the signals (1-5). Only THIS number may become part of
    # an HR ranking: the AI's scores are shown, but they never change a ranking.
    rating: float | None = None
    by_ai: bool = False


class Material(BaseModel):
    """What was read of one project. Internal: never sent to a browser."""

    id: str
    kind: Kind
    title: str
    url: str | None = None
    languages: list[str] = Field(default_factory=list)
    stars: int | None = None
    files: int = 0
    owner_share: float | None = None  # share of recent commits made by the owner of the account
    signals: list[Signal] = Field(default_factory=list)
    texts: dict[str, str] = Field(default_factory=dict)  # ref ("repo1:README.md") -> text
    images: list[bytes] = Field(default_factory=list)  # PDF pages

    def signal(self, id_: SignalId) -> SignalStatus:
        return next((s.status for s in self.signals if s.id == id_), "unknown")
