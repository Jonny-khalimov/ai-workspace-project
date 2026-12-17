"""Data shapes of the lease checker.

Three groups:
  1. Extraction: what the vision model must return (every value with a confidence and a page).
  2. Facts: the same values as plain typed fields. The user checks and edits them in a form.
  3. Report: checks, valuation and texts. Every text has Korean AND English, so the page can switch
     the language without another request.
"""

from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

type Language = Literal["ko", "en"]
type LeaseType = Literal["jeonse", "wolse", "banjeonse"]
type BuildingType = Literal["apartment", "villa", "officetel", "detached", "other"]
type EncumbranceKind = Literal[
    "seizure", "provisional_seizure", "injunction", "trust", "auction", "provisional_registration",
    "tenant_registration", "other",
]
type Confidence = Literal["high", "medium", "low"]
type FieldState = Literal["high", "medium", "low", "missing", "edited"]
type Status = Literal["ok", "caution", "high", "unknown"]

MAX_WON = 1_000_000_000_000  # 1 trillion won: above this it is a misread number
MAX_CLAUSES = 40


# --- 1. Extraction (the model's JSON) ----------------------------------------------------------


class XText(BaseModel):
    value: str | None = None
    confidence: Confidence = "low"
    page: int | None = None


class XNumber(BaseModel):
    value: float | None = None
    confidence: Confidence = "low"
    page: int | None = None


class XClause(BaseModel):
    text: str
    text_en: str | None = None
    page: int | None = None


class ContractExtraction(BaseModel):
    """Amounts in won, dates as YYYY-MM-DD, null for everything that is not readable."""

    is_lease_contract: bool
    lease_type: XText
    address: XText
    building_type: XText
    structure: XText
    area_m2: XNumber
    deposit: XNumber
    monthly_rent: XNumber
    down_payment: XNumber
    down_payment_date: XText
    interim_payment: XNumber
    interim_date: XText
    balance: XNumber
    balance_date: XText
    start_date: XText
    end_date: XText
    landlord: XText
    tenant: XText
    agent: XText
    clauses: list[XClause] = Field(default_factory=list)


class XEncumbrance(BaseModel):
    kind: str
    date: str | None = None
    cancelled: bool = False
    page: int | None = None


class XMortgage(BaseModel):
    max_claim: float | None = None
    date: str | None = None
    cancelled: bool = False
    page: int | None = None


class RegistryExtraction(BaseModel):
    is_registry: bool
    address: XText
    issue_date: XText
    owners: list[XText] = Field(default_factory=list)
    encumbrances: list[XEncumbrance] = Field(default_factory=list)
    mortgages: list[XMortgage] = Field(default_factory=list)


# --- 2. Facts (confirmed by the user) ----------------------------------------------------------

type ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


def _empty_is_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


type OptionalText = Annotated[ShortText | None, BeforeValidator(_empty_is_none)]
type Won = Annotated[int | None, Field(ge=0, le=MAX_WON)]


class Facts(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Clause(Facts):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    text_en: Annotated[str | None, Field(max_length=2000)] = None  # the model's translation
    page: int | None = None
    flagged: bool = False  # the injection guard thinks this text talks to the AI


class ContractFacts(Facts):
    lease_type: LeaseType | None = None
    address: OptionalText = None
    building_type: BuildingType | None = None
    structure: OptionalText = None
    area_m2: Annotated[float | None, Field(gt=0, le=10_000)] = None
    deposit: Won = None
    monthly_rent: Won = None
    down_payment: Won = None
    down_payment_date: date | None = None
    interim_payment: Won = None
    interim_date: date | None = None
    balance: Won = None
    balance_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    landlord: OptionalText = None
    tenant: OptionalText = None
    agent: OptionalText = None
    clauses: list[Clause] = Field(default_factory=list, max_length=MAX_CLAUSES)


class Encumbrance(Facts):
    kind: EncumbranceKind
    registered_on: date | None = None
    cancelled: bool = False
    page: int | None = None


class Mortgage(Facts):
    max_claim: Won = None
    registered_on: date | None = None
    cancelled: bool = False
    page: int | None = None


class RegistryFacts(Facts):
    address: OptionalText = None
    issue_date: date | None = None
    owners: list[ShortText] = Field(default_factory=list, max_length=20)
    encumbrances: list[Encumbrance] = Field(default_factory=list, max_length=30)
    mortgages: list[Mortgage] = Field(default_factory=list, max_length=30)


class FieldMeta(Facts):
    state: FieldState
    page: int | None = None


type Meta = Annotated[dict[Annotated[str, Field(max_length=40)], FieldMeta], Field(max_length=40)]


class ExtractResponse(BaseModel):
    session: str  # signed; proves that this browser passed Turnstile and the limits
    contract: ContractFacts
    contract_meta: Meta
    registry: RegistryFacts | None
    registry_meta: Meta
    needs_review: list[str]  # "contract.deposit", "registry.issue_date", ...
    injection_flagged: bool


# --- 3. Report ---------------------------------------------------------------------------------


class Text(BaseModel):
    ko: str = Field(max_length=2000)
    en: str = Field(max_length=2000)

    @classmethod
    def same(cls, value: str) -> Self:
        return cls(ko=value, en=value)


class Evidence(BaseModel):
    label: Text
    value: Text
    source: Literal["contract", "registry", "market", "calculation"]
    page: int | None = None


class Check(BaseModel):
    id: str = Field(max_length=40)
    group: Literal["price", "registry", "contract", "clauses"]
    status: Status
    title: Text
    finding: Text  # what the rule found, with the numbers
    evidence: list[Evidence] = Field(max_length=20)
    why: Text
    action: Text
    sources: list[str] = Field(max_length=10)
    explanation: Text | None = None  # plain language, written by the LLM from the finding


class Comparable(BaseModel):
    name: str | None = Field(max_length=200)
    dong: str = Field(max_length=100)
    jibun: str | None = Field(max_length=50)
    area_m2: float
    floor: str | None = Field(max_length=10)
    built: int | None
    deal_date: date
    price: int  # won
    direct: bool  # 직거래: without an agent, the price may be unusual


type ValuationStatus = Literal[
    "ok", "no_address", "address_not_found", "address_ambiguous", "unsupported_type", "no_area", "no_deals",
    "api_error", "api_quota",
]


class Valuation(BaseModel):
    status: ValuationStatus
    basis: Literal["same_building", "nearby"] | None = None
    estimated_value: int | None = None
    comparables: list[Comparable] = Field(default_factory=list, max_length=20)
    deals_used: int = 0
    months: int = 12
    incomplete: bool = False  # some months could not be loaded
    resolved_address: str | None = Field(default=None, max_length=300)


class Source(BaseModel):
    id: str = Field(max_length=40)
    title: Text
    url: str = Field(max_length=300)


class NextStep(BaseModel):
    text: Text
    sources: list[str] = Field(max_length=10)


class Report(BaseModel):
    id: str = Field(max_length=64)
    created_at: datetime
    overall: Status
    summary: Text
    by_ai: bool  # false = the AI texts were unavailable or refused; the rule texts are complete
    disclaimer: Text
    checks: list[Check] = Field(max_length=30)
    valuation: Valuation
    contract: ContractFacts
    contract_meta: Meta
    registry: RegistryFacts | None
    registry_meta: Meta
    sources: list[Source] = Field(max_length=30)
    sources_reviewed_on: date
    next_steps: list[NextStep] = Field(max_length=10)
    injection_flagged: bool


class CheckRequest(BaseModel):
    session: str = Field(max_length=1000)
    contract: ContractFacts
    contract_meta: Meta = Field(default_factory=dict)
    registry: RegistryFacts | None = None
    registry_meta: Meta = Field(default_factory=dict)


class SignedReport(BaseModel):
    """The server keeps nothing, so the browser sends the report back. The signature proves that
    it is our report, unchanged: nobody can print an invented "low risk" report with our page."""

    report: Report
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
    page: int | None = None


class AskResponse(BaseModel):
    found: bool
    answer: str
    citations: list[Citation]
