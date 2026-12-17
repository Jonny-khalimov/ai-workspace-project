"""Request and response shapes of the public career page."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from core.career.advice import Advice
from core.career.letter import ItemFeedback, LetterItem
from core.career.portfolio.schemas import PortfolioReview
from core.career.schemas import Language, Line, MatchResult, Posting, Profile, Question, Text

DISCLAIMER = Text(
    ko="점수는 정해진 규칙으로 계산한 참고용 값이며 합격 가능성이 아닙니다. 설명, 문장 제안, 면접 질문은 생성형 AI가 작성했습니다. 사실과 다른 내용은 사용하지 마세요.",
    en="The score comes from fixed rules. It is for reference and is not your chance of getting the job. Explanations, rewrites and "
       "interview questions were written by generative AI. Do not use anything that is not true.",
)  # fmt: skip


class LetterReview(BaseModel):
    item: LetterItem
    feedback: ItemFeedback | None


class CareerReport(BaseModel):
    """The order of the fields is the order on the page: the interview questions always come last."""

    id: str = Field(max_length=64)
    created_at: datetime
    posting: Posting
    profile: Profile
    match: MatchResult
    advice: Advice
    letter: list[LetterReview] = Field(max_length=10)
    portfolio: PortfolioReview | None
    questions: list[Question] = Field(max_length=15)
    lines: list[Line] = Field(max_length=400)  # the masked resume: what "L12" points at
    removed: list[str]  # kinds of personal data that were taken out
    injection_flagged: bool
    disclaimer: Text = DISCLAIMER


class SignedReport(BaseModel):
    """The server keeps nothing, so the browser sends the report back. The signature proves that it is
    our report, unchanged."""

    report: CareerReport
    signature: str = Field(max_length=200)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=1500)


class AskRequest(SignedReport):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=500)]
    language: Language = "ko"
    history: list[ChatTurn] = Field(default_factory=list, max_length=6)


class Citation(BaseModel):
    id: str
    label: Text


class AskResponse(BaseModel):
    found: bool
    answer: str
    citations: list[Citation]
