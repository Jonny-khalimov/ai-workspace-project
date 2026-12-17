"""Data shapes of the career engine.

EVIDENCE: a resume is a list of numbered lines ("L12"). Every fact points at the lines it came from,
so a person can check it, and code can check the model.
"""

from typing import Literal

from pydantic import BaseModel, Field

type Language = Literal["ko", "en"]
type Section = Literal["header", "career", "projects", "skills", "education", "certificates", "languages",
                       "links", "letter", "other"]
type EducationLevel = Literal["none", "highschool", "associate", "bachelor", "master", "doctor"]
EDUCATION_ORDER: tuple[EducationLevel, ...] = ("none", "highschool", "associate", "bachelor", "master", "doctor")


class Text(BaseModel):
    """Every text we show exists in Korean AND English, so switching needs no new request."""

    ko: str
    en: str


class Line(BaseModel):
    """One line of a document, already masked."""

    n: int  # 1, 2, 3 ... shown as L1, L2, L3
    text: str
    section: Section = "other"
    page: int | None = None

    @property
    def ref(self) -> str:
        return f"L{self.n}"


class Evidence(BaseModel):
    ref: str  # "L12", "repo1:README.md", "site1", "pdf:p2"
    quote: str = ""
    page: int | None = None


# --- Profile (what the resume says) --------------------------------------------------------------


class CareerItem(BaseModel):
    company: str
    role: str = ""
    period: str = ""
    achievements: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class ProjectItem(BaseModel):
    name: str
    description: str = ""
    tech: list[str] = Field(default_factory=list)
    role: str = ""
    results: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class FactItem(BaseModel):
    """One line of 학력, 자격증 or 어학."""

    text: str
    evidence: list[Evidence] = Field(default_factory=list)


class Profile(BaseModel):
    education: list[FactItem] = Field(default_factory=list)
    career: list[CareerItem] = Field(default_factory=list)
    projects: list[ProjectItem] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    certificates: list[FactItem] = Field(default_factory=list)
    languages: list[FactItem] = Field(default_factory=list)
    links: int = 0  # only how many: the addresses themselves are personal data


# --- Job posting ---------------------------------------------------------------------------------


class Requirement(BaseModel):
    """One 자격요건 or 우대사항. No `skills` = nothing that code can check ("good communication")."""

    id: str = Field(max_length=20)
    text: str = Field(min_length=1, max_length=300)
    required: bool
    skills: list[str] = Field(default_factory=list, max_length=12)
    match: Literal["all", "any"] = "all"  # "Java 또는 Kotlin" = any
    weight: float = Field(default=1.0, ge=0, le=10)
    aliases: dict[str, list[str]] = Field(default_factory=dict)  # other names of unknown skills


class Posting(BaseModel):
    title: str = ""
    company: str = ""
    duties: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    min_years: int | None = None  # None = not asked for
    education: EducationLevel = "none"


# --- Match result --------------------------------------------------------------------------------

type MatchStatus = Literal["met", "weak", "missing", "unscored"]


class RequirementResult(BaseModel):
    id: str
    text: str
    required: bool
    status: MatchStatus
    score: float | None  # 0-1, None = unscored
    weight: float = 1.0
    matched: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    note: Text


class Component(BaseModel):
    """One part of the total: score (0-100) x its share of the weight = points."""

    id: Literal["required", "preferred", "experience", "education", "portfolio"]
    label: Text
    score: float
    weight: float  # share after leaving out the parts that do not apply; the shares sum to 1
    points: float
    detail: Text
    evidence: list[Evidence] = Field(default_factory=list)


class MatchResult(BaseModel):
    total: float  # 0-100
    components: list[Component]
    requirements: list[RequirementResult]
    years: float
    education: EducationLevel


# --- Interview questions -------------------------------------------------------------------------

type QuestionGroup = Literal["technical", "project", "behavioral", "company", "gap"]
QUESTION_GROUPS: tuple[QuestionGroup, ...] = ("technical", "project", "behavioral", "company", "gap")


class Question(BaseModel):
    group: QuestionGroup
    question: Text
    why: Text
    good_answer: Text
    outline: Text | None = None  # job seekers only: built from their own experience
    evidence: list[Evidence] = Field(default_factory=list)
