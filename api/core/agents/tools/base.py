"""What every agent tool shares: the run context, the tool definition and its output.

A tool = name + description + a Pydantic model for its arguments + an async function.
The Pydantic model is used twice:
  1. its JSON Schema is what the model sees (provider-neutral ToolSpec),
  2. it VALIDATES the model's arguments before the tool runs (models make mistakes).

Read tools run immediately. Action tools (email, calendar) only `prepare` a payload; it
runs after a human approved it (see core/agents/graph.py).
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel

from app.config import Settings
from core.agents.store import AgentStore, Claims, DocumentInfo, Member, UserInfo
from core.db import DbPool
from core.email import EmailSender
from core.llm.gateway import LLMGateway
from core.llm.types import ToolSpec
from core.rag.prompt import Language, PromptSource
from core.retrieval.query import HistoryMessage
from core.retrieval.search import SearchOptions, SearchResponse

type ToolKind = Literal["read", "action"]
type Emit = Callable[[str, dict[str, Any]], None]


class Searcher(Protocol):
    async def search(
        self,
        query: str,
        claims: Claims,
        team_ids: Sequence[UUID],
        document_ids: Sequence[UUID] | None = None,
        history: Sequence[HistoryMessage] | None = None,
        top_k: int = 5,
        options: SearchOptions | None = None,
    ) -> SearchResponse: ...


@dataclass(frozen=True)
class AgentConfig:
    max_steps: int = 6
    deadline_s: float = 120.0
    temperature: float = 0.2
    max_tokens: int = 2048
    tool_result_chars: int = 6000
    history_turns: int = 3
    action_ttl_minutes: int = 30
    max_recipients: int = 5
    summary_batch_tokens: int = 2500
    summary_max_chunks: int = 80
    summary_max_tokens: int = 1200
    search_top_k: int = 5
    report_top_k: int = 8

    @classmethod
    def from_settings(cls, s: Settings) -> "AgentConfig":
        return cls(
            max_steps=s.agent_max_steps,
            deadline_s=s.agent_deadline_s,
            temperature=s.agent_temperature,
            max_tokens=s.agent_max_tokens,
            tool_result_chars=s.agent_tool_result_chars,
            history_turns=s.agent_history_turns,
            action_ttl_minutes=s.agent_action_ttl_minutes,
            max_recipients=s.agent_max_recipients,
            summary_batch_tokens=s.summary_batch_tokens,
            summary_max_chunks=s.summary_max_chunks,
            summary_max_tokens=s.summary_max_tokens,
            search_top_k=s.answer_top_k,
        )


@dataclass
class ToolContext:
    """Everything a tool may use. Built per request; NEVER stored in a checkpoint
    (it holds the user's claims, the DB pool and the gateway)."""

    run_id: UUID
    user_id: UUID
    user_email: str | None
    user_name: str | None
    org_id: UUID
    claims: Claims
    team_ids: list[UUID]
    conversation_id: UUID
    language: Language
    pool: DbPool
    store: AgentStore
    gateway: LLMGateway
    searcher: Searcher
    email: EmailSender
    config: AgentConfig
    documents: list[DocumentInfo] = field(default_factory=list)
    members: list[Member] = field(default_factory=list)
    scope_document_ids: list[UUID] = field(default_factory=list)  # "ask about this document"
    include_private: bool = False  # Feature 2: the user asked to search their private documents too
    emit: Emit = lambda _name, _data: None
    # Set by the tools node before each call:
    source_offset: int = 0  # a tool numbers its new sources from source_offset + 1
    progress: Callable[[str], None] = lambda _label: None  # update the running step's label
    # Step 11: what this run has READ that Prompt Guard flagged (or could not scan yet).
    # Tools report it with note_chunk / note_document; the graph keeps it in the run state.
    risk_flagged: set[str] = field(default_factory=set)
    risk_unscanned: set[str] = field(default_factory=set)
    risk_documents: set[str] = field(default_factory=set)

    def note_chunk(self, chunk_id: UUID, document_title: str, *, flagged: bool, unscanned: bool) -> None:
        if flagged:
            self.risk_flagged.add(str(chunk_id))
            self.risk_documents.add(document_title)
        elif unscanned:
            self.risk_unscanned.add(str(chunk_id))
            self.risk_documents.add(document_title)

    def note_document(self, doc: DocumentInfo) -> None:
        """A whole document went into the context (e.g. a summary): its flags count."""
        if doc.flagged_chunks:
            self.risk_flagged.add(f"document:{doc.id}")
            self.risk_documents.add(doc.title)
        elif not doc.scan_done:
            self.risk_unscanned.add(f"document:{doc.id}")
            self.risk_documents.add(doc.title)

    def document(self, document_id: UUID) -> DocumentInfo:
        for doc in self.documents:
            if doc.id == document_id:
                return doc
        raise ToolError(f"문서를 찾을 수 없습니다 (id={document_id}). 사용할 수 있는 문서 목록의 id만 쓰세요.")

    def user(self) -> UserInfo:
        return UserInfo(user_id=self.user_id, org_id=self.org_id, email=self.user_email, full_name=self.user_name)

    def allowed_emails(self) -> set[str]:
        allowed = {m.email.lower() for m in self.members}
        if self.user_email:
            allowed.add(self.user_email.lower())
        return allowed


class ToolError(Exception):
    """A clean message for the model (and the timeline). Never contains internals."""


@dataclass
class ToolOutput:
    content: str  # what the model sees (cut to tool_result_chars)
    summary: str  # one short line for the UI timeline / tool_result event
    sources: list[PromptSource] = field(default_factory=list)  # numbered from source_offset + 1
    artifact: dict[str, Any] | None = None  # shown by the UI (report, compare table, ...)


type ReadRun = Callable[[ToolContext, Any], Awaitable[ToolOutput]]
type Prepare = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]
type Label = Callable[[ToolContext, Any], str]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    kind: ToolKind
    label: Label
    run: ReadRun | None = None  # read tools
    prepare: Prepare | None = None  # action tools: validated payload to show for approval

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=clean_schema(self.args))


def clean_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The arguments' JSON Schema without Pydantic's `title` noise (smaller prompt)."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "title" or not isinstance(v, str)}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    schema: dict[str, Any] = strip(model.model_json_schema())
    return schema


LANGUAGE_NAME_KO = {"ko": "한국어", "en": "영어(English)"}
# The explicit answer-language line (the same marker as the answer prompt, core/rag/prompt.py).
ENGLISH_OUTPUT_RULE = (
    "\nANSWER LANGUAGE: English\n- 출처가 한국어여도 결과는 반드시 영어(English)로 쓰세요. 숫자·날짜·금액은 출처 그대로 쓰고, "
    "조항 이름은 \"Article 10 (제10조)\"처럼 영어 뒤 괄호에 한국어 원문을 쓰세요. [n] 인용 번호 규칙은 그대로 지키세요."
)


def output_rule(ctx: "ToolContext") -> str:
    """Extra prompt line for tool prompts (summaries, reports, comparisons) in English mode."""
    return ENGLISH_OUTPUT_RULE if ctx.language == "en" else ""


def ko_en(ctx: ToolContext, ko: str, en: str) -> str:
    return ko if ctx.language == "ko" else en
