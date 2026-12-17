"""Request and response shapes of the HR tool."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from core.career.advice import ApplicantSummary
from core.career.portfolio.schemas import PortfolioReview
from core.career.schemas import EducationLevel, Line, MatchResult, Profile, Question, Requirement, Text

BANNER = Text(
    ko="AI 평가는 참고용이며, 최종 판단은 담당자가 합니다.",
    en="The AI assessment is for reference only. A person makes the final decision.",
)
AI_LABEL = Text(
    ko="점수는 정해진 규칙으로 계산했습니다. 요약, 포트폴리오 의견, 면접 질문은 생성형 AI가 작성했습니다.",
    en="The score comes from fixed rules. The summary, the portfolio comments and the interview questions were written by generative AI.",
)
type Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
type Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=20_000)]
type Criteria = Annotated[list[Requirement], Field(min_length=1, max_length=30)]
type ApplicantStatus = Literal["processing", "ready", "failed"]


class ExtractRequest(BaseModel):
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=30, max_length=12_000)]


class ExtractedCriteria(BaseModel):
    title: str
    criteria: list[Requirement]
    min_years: int | None
    education: EducationLevel
    blocked: list[str]  # items that name a protected attribute ("30대 우대"): not allowed as criteria


class OpeningCreate(BaseModel):
    title: Title
    description: Description = ""
    criteria: Criteria
    min_years: int | None = Field(default=None, ge=1, le=40)
    education: EducationLevel = "none"
    portfolio_weight: float = Field(default=0, ge=0, le=0.5)


class OpeningUpdate(BaseModel):
    """Only the fields that were sent are changed."""

    title: Title | None = None
    description: Description | None = None
    criteria: Criteria | None = None
    min_years: int | None = Field(default=None, ge=1, le=40)
    education: EducationLevel | None = None
    portfolio_weight: float | None = Field(default=None, ge=0, le=0.5)
    status: Literal["open", "closed"] | None = None


class OpeningOut(BaseModel):
    id: UUID
    title: str
    description: str
    criteria: list[Requirement]
    min_years: int | None
    education: EducationLevel
    portfolio_weight: float
    status: Literal["open", "closed"]
    closed_at: datetime | None
    delete_on: date | None = None  # closed openings: when the applicants are deleted
    applicants: int
    processing: int
    needs_rescore: bool  # the criteria are newer than a score
    created_at: datetime


class ApplicantRow(BaseModel):
    """One line of the ranking. No name and no contact data."""

    id: UUID
    number: int
    status: ApplicantStatus
    error_code: str | None
    total: float
    match: MatchResult
    has_links: bool
    injection_flagged: bool
    created_at: datetime


class ApplicantOut(ApplicantRow):
    opening_id: UUID
    opening_title: str
    lines: list[Line]
    removed: list[str]
    profile: Profile | None
    portfolio: PortfolioReview | None
    summary: ApplicantSummary | None
    questions: list[Question] | None
    banner: Text = BANNER
    ai_label: Text = AI_LABEL


class RejectedFile(BaseModel):
    filename: str
    message: str


class UploadResult(BaseModel):
    added: list[int]  # the numbers of the new applicants
    rejected: list[RejectedFile]


class IdentityOut(BaseModel):
    full_name: str | None
    emails: list[str]
    phones: list[str]
    links: list[str]


class AuditEntry(BaseModel):
    id: int
    created_at: datetime
    action: str
    actor_name: str | None  # null = the system (retention) or a deleted account
    by_system: bool
    opening_id: UUID | None
    opening_title: str | None
    applicant_number: int | None


class LegalNote(BaseModel):
    id: str
    text: Text
    sources: list[dict[str, str]]  # title_ko, title_en, article, url


class HiringInfo(BaseModel):
    reviewed_on: date
    retention_days: int
    max_files: int
    max_file_mb: int
    notes: list[LegalNote]
