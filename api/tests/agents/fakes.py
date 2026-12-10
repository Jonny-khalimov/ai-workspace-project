"""Offline fakes for the agent: a scripted tool-calling model, an in-memory agent store
(with "RLS" by user id), a recording email sender and helpers to run the service."""

import io
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import InMemorySaver

from core.agents.service import AgentService, AgentTurn
from core.agents.store import (
    ActionRecord,
    ActionType,
    DocumentInfo,
    Member,
    RunRecord,
    RunStatus,
    UserInfo,
)
from core.agents.tools.base import AgentConfig
from core.agents.tools.chunks import DocChunk
from core.email import OutgoingEmail
from core.ingestion.chunking import ChunkSettings, chunk_document
from core.ingestion.registry import parse_document
from core.llm.base import LLMProvider
from core.llm.catalog import ModelSpec
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage, Completion, ToolCall, ToolCompletion, ToolSpec
from core.rag.service import ChatEvent
from core.retrieval.query import HistoryMessage
from tests.llm.fakes import make_gateway, ref
from tests.rag.fakes import MemoryChatStore, result, response

AGENT_SPEC = ModelSpec(max_context_tokens=1_000_000, supports_json=True, supports_tools=True)

ME = uuid4()
OTHER = uuid4()
ORG = uuid4()
TEAM = uuid4()
DOC_V1 = UUID("00000000-0000-0000-0000-0000000000a1")
DOC_V2 = UUID("00000000-0000-0000-0000-0000000000a2")
ME_EMAIL = "me@company.test"
COLLEAGUE = "minji@company.test"


def claims_for(user_id: UUID) -> dict[str, Any]:
    return {"sub": str(user_id), "role": "authenticated"}


CLAIMS = claims_for(ME)


def call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"call_{uuid4().hex[:8]}", name=name, arguments=arguments)


def turn(*calls: ToolCall, text: str = "") -> ToolCompletion:
    return ToolCompletion(text=text, tool_calls=list(calls), tokens_in=10, tokens_out=5)


class ScriptedModel(LLMProvider):
    """generate_with_tools returns the scripted turns in order; generate / generate_json the
    scripted texts. Records what the model was offered."""

    def __init__(self, turns: list[ToolCompletion | Exception], texts: list[str] | None = None,
                 json: list[str] | None = None, hang: bool = False) -> None:
        self.name = "fake"
        self.turns = list(turns)
        self.texts = list(texts or [])
        self.json = list(json or [])
        self.hang = hang
        self.offered: list[list[str]] = []
        self.tool_messages: list[list[ChatMessage]] = []
        self.generate_prompts: list[list[ChatMessage]] = []

    async def generate_with_tools(self, model: str, messages: Sequence[ChatMessage], tools: Sequence[ToolSpec],
                                  **_: object) -> ToolCompletion:
        if self.hang:
            import asyncio

            await asyncio.sleep(3600)
        self.offered.append([t.name for t in tools])
        self.tool_messages.append(list(messages))
        outcome = self.turns.pop(0) if self.turns else turn(text="끝.")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def generate(self, model: str, messages: Sequence[ChatMessage], **_: object) -> Completion:  # type: ignore[override]
        self.generate_prompts.append(list(messages))
        return Completion(text=self.texts.pop(0) if self.texts else "요약 [1]", tokens_in=10, tokens_out=5)

    async def generate_json(self, model: str, messages: Sequence[ChatMessage], schema: Any, **_: object) -> Completion:  # type: ignore[override]
        self.generate_prompts.append(list(messages))
        return Completion(text=self.json.pop(0) if self.json else "{}", tokens_in=10, tokens_out=5)


def agent_gateway(model: ScriptedModel, *, real_time: bool = False) -> LLMGateway:
    gateway, _ = make_gateway({"fake": model}, [ref("fake", "agent-model", AGENT_SPEC)], real_time=real_time)
    return gateway


class RecordingEmail:
    provider = "mailpit"

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[OutgoingEmail] = []
        self.fail = fail

    async def send(self, email: OutgoingEmail) -> str:
        if self.fail:
            from core.email import EmailError

            raise EmailError("메일 서버 오류")
        self.sent.append(email)
        return f"<msg-{len(self.sent)}@test>"


@dataclass
class FakeAgentStore:
    """AgentStore in memory. get_* filter by the caller's user id, like RLS does."""

    pool: Any = None  # security events are only logged (no database in offline tests)
    documents_list: list[DocumentInfo] = field(default_factory=list)
    members_list: list[Member] = field(default_factory=lambda: [
        Member(ME, "나", ME_EMAIL), Member(uuid4(), "김민지", COLLEAGUE),
    ])
    runs: dict[UUID, RunRecord] = field(default_factory=dict)
    run_updates: list[dict[str, Any]] = field(default_factory=list)
    actions: dict[UUID, ActionRecord] = field(default_factory=dict)
    reports: dict[UUID, dict[str, Any]] = field(default_factory=dict)
    report_owner: dict[UUID, UUID] = field(default_factory=dict)

    async def user_info(self, claims: dict[str, Any]) -> UserInfo:
        uid = UUID(claims["sub"])
        return UserInfo(user_id=uid, org_id=ORG, email=ME_EMAIL if uid == ME else "other@company.test", full_name="나")

    async def team_ids(self, claims: dict[str, Any]) -> list[UUID]:
        return [TEAM]

    async def members(self, claims: dict[str, Any]) -> list[Member]:
        return list(self.members_list)

    async def documents(self, claims: dict[str, Any], team_ids: list[UUID], limit: int = 50, **_: Any) -> list[DocumentInfo]:
        return list(self.documents_list)

    async def history(self, claims: dict[str, Any], conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        return []

    async def create_run(self, user: UserInfo, conversation_id: UUID, question: str) -> UUID:
        run_id = uuid4()
        self.runs[run_id] = RunRecord(run_id, user.user_id, conversation_id, "running", question)
        return run_id

    async def update_run(self, run_id: UUID, *, status: RunStatus, steps: list[dict[str, Any]], llm_calls: int,
                         models: list[str], error: str | None = None) -> None:
        self.runs[run_id] = replace(self.runs[run_id], status=status)
        self.run_updates.append({"status": status, "steps": steps, "llm_calls": llm_calls, "models": models})

    async def get_run(self, claims: dict[str, Any], run_id: UUID) -> RunRecord | None:
        run = self.runs.get(run_id)
        return run if run and str(run.user_id) == claims["sub"] else None

    async def create_action(self, *, action_id: UUID, run_id: UUID, user: UserInfo, type: ActionType,
                            payload: dict[str, Any], ttl: timedelta,
                            risk: dict[str, Any] | None = None) -> ActionRecord:
        now = datetime.now(UTC)
        self.actions.setdefault(action_id, ActionRecord(
            id=action_id, run_id=run_id, user_id=user.user_id, type=type, proposed_payload=payload, final_payload=None,
            status="pending", expires_at=now + ttl, decided_at=None, executed_at=None, result=None, error=None,
            created_at=now, risk=risk,
        ))
        return self.actions[action_id]

    async def get_action(self, claims: dict[str, Any], action_id: UUID) -> ActionRecord | None:
        action = self.actions.get(action_id)
        return action if action and str(action.user_id) == claims["sub"] else None

    async def decide_action(self, action_id: UUID, user_id: UUID, status: Any, final_payload: dict[str, Any] | None = None) -> bool:
        action = self.actions.get(action_id)
        if action is None or action.user_id != user_id or action.status != "pending":
            return False
        if status == "approved" and action.expires_at <= datetime.now(UTC):
            return False
        self.actions[action_id] = replace(action, status=status, final_payload=final_payload, decided_at=datetime.now(UTC))
        return True

    async def claim_execution(self, action_id: UUID, user_id: UUID) -> dict[str, Any] | None:
        action = self.actions[action_id]
        if action.status != "approved" or action.executed_at is not None or action.user_id != user_id:
            return None
        self.actions[action_id] = replace(action, executed_at=datetime.now(UTC))
        return action.final_payload

    async def finish_action(self, action_id: UUID, *, ok: bool, result: dict[str, Any] | None = None,
                            error: str | None = None) -> None:
        self.actions[action_id] = replace(self.actions[action_id], status="executed" if ok else "failed",
                                          result=result, error=error)

    async def save_report(self, *, user: UserInfo, run_id: UUID, topic: str, title: str, sections: dict[str, str],
                          markdown: str, citations: list[dict[str, Any]]) -> UUID:
        report_id = uuid4()
        self.reports[report_id] = {"id": report_id, "title": title, "topic": topic, "sections": sections,
                                   "markdown": markdown, "citations": citations}
        self.report_owner[report_id] = user.user_id
        return report_id

    async def get_report(self, claims: dict[str, Any], report_id: UUID) -> dict[str, Any] | None:
        if self.report_owner.get(report_id) != UUID(claims["sub"]):
            return None
        return self.reports.get(report_id)


class FakeSearch:
    def __init__(self, contents: list[str] | None = None, relevant: bool = True) -> None:
        self.queries: list[str] = []
        self.results = [result(f"제{10 + i}조", c, doc=DOC_V1) for i, c in enumerate(contents or [
            "제10조(연차휴가) ① 회사는 1년간 80퍼센트 이상 출근한 직원에게 15일의 유급휴가를 준다.",
            "제11조(병가) 연간 60일의 범위에서 병가를 받을 수 있다.",
        ])]
        self.relevant = relevant

    async def search(self, query: str, claims: dict[str, Any], team_ids: Sequence[UUID], document_ids: Any = None,
                     history: Any = None, top_k: int = 5, options: Any = None) -> Any:
        self.queries.append(query)
        return response(self.results[:top_k], relevant=self.relevant)


def docs() -> list[DocumentInfo]:
    when = datetime(2026, 12, 7, tzinfo=UTC)
    return [DocumentInfo(DOC_V1, "취업규칙", TEAM, when), DocumentInfo(DOC_V2, "취업규칙 v2", TEAM, when)]


def make_service(model: ScriptedModel, *, store: FakeAgentStore | None = None, email: RecordingEmail | None = None,
                 search: FakeSearch | None = None, config: AgentConfig | None = None, checkpointer: Any = None,
                 real_time: bool = False) -> tuple[AgentService, FakeAgentStore, RecordingEmail, MemoryChatStore]:
    store = store or FakeAgentStore(documents_list=docs())
    email = email or RecordingEmail()
    chat_store = MemoryChatStore()
    search = search or FakeSearch()
    service = AgentService(
        pool=None, gateway=agent_gateway(model, real_time=real_time), searcher_factory=lambda _gw: search,
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(), email=email,
        chat_store=chat_store, config=config or AgentConfig(), store=store,  # type: ignore[arg-type]
    )
    return service, store, email, chat_store


async def start(service: AgentService, question: str, claims: dict[str, Any] = CLAIMS) -> AgentTurn:
    return await service.start_turn(question, claims, [TEAM])


async def collect(events: AsyncIterator[ChatEvent]) -> list[ChatEvent]:
    return [e async for e in events]


def by_name(events: list[ChatEvent], name: str) -> list[dict[str, Any]]:
    return [e.data for e in events if e.event == name]


def rules_chunks(data: bytes, title: str = "취업규칙") -> list[DocChunk]:
    """The REAL parser + chunker on a fixture, as the DocChunks the tools load from the DB."""
    parsed = parse_document(data, "docx", title)
    chunks = chunk_document(parsed, ChunkSettings())
    return [
        DocChunk(id=uuid4(), index=c.chunk_index, content=c.content[c.overlap_chars:].strip(),
                 heading_path=c.heading_path, page_start=c.page_start, page_end=c.page_end, chunk_type=c.chunk_type)
        for c in chunks
    ]


def docx_with(paragraphs: list[str]) -> bytes:
    from docx import Document

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
