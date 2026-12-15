"""AgentService: runs the LangGraph agent for one chat message and streams SSE events.

    start_turn()  conversation + user message + agent_runs row
    stream()      meta -> agent_step* / tool_result* -> token* -> citations
                  -> approval_required (if an action waits) -> done
    resume()      after POST /agent/actions/{id}/approve|reject: the same graph continues from
                  its Postgres checkpoint (thread id = run id) and streams the rest

Persistence: the LangGraph checkpointer stores the graph state after every step in the
`agent_checkpoints` schema. A paused run survives a server restart: resume() builds a NEW
graph object, and the checkpointer loads the saved state by thread id.

Ownership: the thread id alone is never trusted. Before resuming we read the action AND the
run AS THE USER (RLS): someone else's run or action is "not found".
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from typing import Any, cast
from uuid import UUID, uuid4

import anyio
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from core.agents.graph import AgentState, build_graph, done_labels, dump_message, source_from_dict
from core.agents.prompts import system_prompt
from core.agents.router import wants_action
from core.agents.store import ActionRecord, AgentStore, Claims, RunStatus, UserInfo
from core.agents.tools import ACTION_TOOLS, READ_TOOLS
from core.agents.tools.base import AgentConfig, Searcher, ToolContext
from core.email import EmailSender
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage, JSONResult, LLMResponse, ToolCall, ToolResponse
from core.rag.citations import Citation, process_citations
from core.rag.prompt import Language, detect_language, resolve_language
from core.rag.service import ChatEvent, friendly_error
from core.rag.store import AssistantRecord, ChatStore, make_title
from core.retrieval.query import HistoryMessage
from core.security.canary import canary_instruction, leaked, new_canary, safe_message
from core.security.events import record_security_event

logger = logging.getLogger(__name__)

CHECKPOINT_SCHEMA = "agent_checkpoints"
PIECE_CHARS = 24  # the final answer is sent as token events of this size


async def open_checkpointer(database_url: str, max_size: int = 5) -> tuple[BaseCheckpointSaver[Any], AsyncConnectionPool[Any]]:
    """LangGraph's Postgres checkpointer in its own schema.

    The checkpointer creates unqualified tables (checkpoints, checkpoint_blobs, ...); its
    connections set `search_path=agent_checkpoints`, so they land in that schema, which the
    public API cannot see. autocommit + prepare_threshold=0 are what the library requires.
    """
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        database_url,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                "options": f"-c search_path={CHECKPOINT_SCHEMA}"},
        min_size=1,
        max_size=max_size,
        open=False,
    )
    await pool.open(wait=True, timeout=10)
    saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
    await saver.setup()  # creates/migrates its tables (idempotent)
    return saver, pool


class MeteredGateway:
    """Counts the LLM calls of one run (for agent_runs, the done event and the eval).
    Everything else is passed through to the real gateway."""

    def __init__(self, inner: LLMGateway) -> None:
        self.inner = inner
        self.calls = 0
        self.models: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def _count(self, response: LLMResponse) -> None:
        self.calls += 1
        if response.model not in self.models:
            self.models.append(response.model)

    async def generate(self, *args: Any, **kwargs: Any) -> LLMResponse:
        response = await self.inner.generate(*args, **kwargs)
        self._count(response)
        return response

    async def generate_json(self, *args: Any, **kwargs: Any) -> JSONResult[Any]:
        result = await self.inner.generate_json(*args, **kwargs)
        self._count(result.response)
        return result

    async def generate_with_tools(self, *args: Any, **kwargs: Any) -> ToolResponse:
        response = await self.inner.generate_with_tools(*args, **kwargs)
        self._count(response)
        return response


class ActionRefusedError(Exception):
    """A prepared action was not allowed (e.g. a recipient outside the organization). Safe to show."""


class RunNotFoundError(Exception):
    """The run does not exist or belongs to someone else."""


@dataclass(frozen=True)
class AgentTurn:
    question: str
    claims: Claims
    user: UserInfo
    team_ids: list[UUID]
    conversation_id: UUID
    conversation_title: str
    new_conversation: bool
    user_message_id: UUID
    assistant_message_id: UUID
    run_id: UUID
    history: list[HistoryMessage]
    document_ids: list[UUID] = field(default_factory=list)
    language: Language | None = None  # Feature 2: None = the language of the question
    include_private: bool = False  # Feature 2: also use the user's own private documents
    prepared: ToolCall | None = None  # Feature 3: the action to propose, made by a button


@dataclass
class _Segment:
    """One stretch of work: the first run, or the continuation after an approval."""

    run_id: UUID
    conversation_id: UUID
    assistant_message_id: UUID
    claims: Claims
    started: float = field(default_factory=time.perf_counter)
    saved: bool = False
    language: str | None = None  # the answer language (saved on the message for the hover cards)


class AgentService:
    def __init__(
        self,
        *,
        pool: Any,
        gateway: LLMGateway,
        searcher_factory: Callable[[LLMGateway], Searcher],
        checkpointer: BaseCheckpointSaver[Any] | None,
        email: EmailSender,
        chat_store: ChatStore,
        config: AgentConfig | None = None,
        store: AgentStore | None = None,
    ) -> None:
        self.pool = pool
        self.gateway = gateway
        self.searcher_factory = searcher_factory
        self.checkpointer = checkpointer
        self.email = email
        self.chat_store = chat_store
        self.config = config or AgentConfig()
        self.store = store or AgentStore(pool)

    # ---- public API --------------------------------------------------------------------

    async def start_turn(
        self,
        question: str,
        claims: Claims,
        team_ids: list[UUID],
        conversation_id: UUID | None = None,
        *,
        document_ids: list[UUID] | None = None,
        language: Language | None = None,
        include_private: bool = False,
    ) -> AgentTurn:
        """Conversation + user message + run row. Raises ConversationNotFoundError before streaming."""
        user = await self.store.user_info(claims)
        title = make_title(question)
        conv_id, created = await self.chat_store.ensure_conversation(claims, conversation_id, title)
        history = [] if created else await self.store.history(claims, conv_id, self.config.history_turns * 2)
        user_message_id = uuid4()
        await self.chat_store.add_user_message(claims, conv_id, user_message_id, question)
        run_id = await self.store.create_run(user, conv_id, question)
        return AgentTurn(
            question=question, claims=claims, user=user, team_ids=list(team_ids), conversation_id=conv_id,
            conversation_title=title, new_conversation=created, user_message_id=user_message_id,
            assistant_message_id=uuid4(), run_id=run_id, history=history,
            document_ids=sorted(set(document_ids or []), key=str),
            language=language or resolve_language(user.answer_language, question),
            include_private=include_private,
        )

    async def propose(
        self, request: str, claims: Claims, team_ids: list[UUID], tool: str, arguments: dict[str, Any],
        *, language: Language | None = None,
    ) -> dict[str, Any]:
        """An action made by a button, not by the model (Feature 3: "send the minutes by email").

        The same run, the same validation (recipient allowlist) and the same approval as an action the
        model asks for, only without a model call. Returns what the approval card needs."""
        turn = await self.start_turn(request, claims, team_ids, language=language)
        turn = replace(turn, prepared=ToolCall(id=f"call_{uuid4().hex[:12]}", name=tool, arguments=arguments))
        approval: dict[str, Any] | None = None
        refused = ""
        async for event in self.stream(turn):
            if event.event == "approval_required":
                approval = event.data
            elif event.event == "citations":
                refused = str(event.data.get("content") or "")
            elif event.event == "error":
                refused = str(event.data.get("message") or "")
        if approval is None:
            raise ActionRefusedError(refused)
        return {**approval, "conversation_id": str(turn.conversation_id)}

    async def stream(self, turn: AgentTurn) -> AsyncIterator[ChatEvent]:
        segment = _Segment(turn.run_id, turn.conversation_id, turn.assistant_message_id, turn.claims)
        yield ChatEvent("meta", {
            "conversation_id": str(turn.conversation_id), "conversation_title": turn.conversation_title,
            "new_conversation": turn.new_conversation, "user_message_id": str(turn.user_message_id),
            "assistant_message_id": str(turn.assistant_message_id), "route": "agent", "run_id": str(turn.run_id),
        })
        try:
            ctx, metered = await self._context(turn.claims, turn.user, turn.run_id, turn.conversation_id,
                                               turn.team_ids, turn.question, turn.document_ids,
                                               language=turn.language, include_private=turn.include_private)
            segment.language = ctx.language
            call = turn.prepared
            actions = call is not None or wants_action(turn.question)
            tools = READ_TOOLS + (ACTION_TOOLS if actions else [])
            scope = [d for d in ctx.documents if d.id in set(turn.document_ids)]
            canary = new_canary()
            system = system_prompt(user_name=turn.user.full_name, user_email=turn.user.email, members=ctx.members,
                                   documents=ctx.documents, scope=scope, actions_enabled=actions,
                                   language=ctx.language)
            system += canary_instruction(canary)
            messages = [ChatMessage(role="system", content=system)]
            messages += [ChatMessage(role=m.role, content=m.content) for m in turn.history]
            messages.append(ChatMessage(role="user", content=turn.question))
            if call:
                messages.append(ChatMessage(role="assistant", content="", tool_calls=[call]))
            initial: AgentState = {
                "tool_names": [t.name for t in tools], "messages": [dump_message(m) for m in messages],
                "pending_calls": [call.model_dump(mode="json")] if call else [], "prepared": call is not None,
                "pending_action": None, "sources": [], "steps": [], "artifacts": [],
                "model_calls": 0, "validation_errors": 0, "final": None, "status": "running",
                "canary": canary, "risk": {"flagged": [], "unscanned": [], "documents": []},
            }
        except Exception as err:  # noqa: BLE001
            logger.exception("agent_setup_failed run=%s", turn.run_id)
            async for event in self._fail(segment, err, [], 0, []):
                yield event
            return
        async for event in self._run_segment(segment, ctx, metered, initial):
            yield event

    async def resume(self, claims: Claims, action: ActionRecord) -> AsyncIterator[ChatEvent]:
        """Continue a paused run after the user decided (the API already saved the decision)."""
        run = await self.store.get_run(claims, action.run_id)  # as the user: ownership check (RLS)
        if run is None or run.user_id != action.user_id:
            raise RunNotFoundError(str(action.run_id))
        user = await self.store.user_info(claims)
        segment = _Segment(run.id, run.conversation_id, uuid4(), claims)
        yield ChatEvent("meta", {
            "conversation_id": str(run.conversation_id), "assistant_message_id": str(segment.assistant_message_id),
            "route": "agent", "run_id": str(run.id), "resumed": True, "action_id": str(action.id),
        })
        try:
            team_ids = await self.store.team_ids(claims)
            language = resolve_language(user.answer_language, run.question)  # the current preference
            ctx, metered = await self._context(claims, user, run.id, run.conversation_id, team_ids, run.question, [],
                                               language=language)
            segment.language = ctx.language
        except Exception as err:  # noqa: BLE001
            logger.exception("agent_resume_setup_failed run=%s", run.id)
            async for event in self._fail(segment, err, [], 0, []):
                yield event
            return
        async for event in self._run_segment(segment, ctx, metered, Command(resume={"action_id": str(action.id)})):
            yield event

    # ---- internals ---------------------------------------------------------------------

    async def _context(
        self, claims: Claims, user: UserInfo, run_id: UUID, conversation_id: UUID, team_ids: list[UUID],
        question: str, document_ids: list[UUID], *, language: Language | None = None, include_private: bool = False,
    ) -> tuple[ToolContext, MeteredGateway]:
        metered = MeteredGateway(self.gateway)
        gateway = cast(LLMGateway, metered)
        ctx = ToolContext(
            run_id=run_id, user_id=user.user_id, user_email=user.email, user_name=user.full_name, org_id=user.org_id,
            claims=claims, team_ids=team_ids, conversation_id=conversation_id,
            language=language or detect_language(question), include_private=include_private,
            pool=self.pool, store=self.store, gateway=gateway, searcher=self.searcher_factory(gateway),
            email=self.email, config=self.config,
            documents=await self.store.documents(claims, team_ids, include_private=include_private,
                                                 document_ids=list(document_ids)),
            members=await self.store.members(claims),
            scope_document_ids=list(document_ids),
        )
        return ctx, metered

    async def _run_segment(
        self, segment: _Segment, ctx: ToolContext, metered: MeteredGateway, graph_input: Any
    ) -> AsyncIterator[ChatEvent]:
        queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()
        ctx.emit = lambda name, data: queue.put_nowait(ChatEvent(name, data))  # type: ignore[arg-type]
        graph = build_graph(ctx, self.checkpointer)
        config: Any = {"configurable": {"thread_id": str(segment.run_id)}}
        outcome: dict[str, Any] = {"kind": "done"}
        timeline: list[dict[str, Any]] = []  # steps seen via events (kept even if the graph is cut off)

        async def drive() -> None:
            try:
                async with asyncio.timeout(self.config.deadline_s):
                    async for chunk in graph.astream(graph_input, config, stream_mode="updates"):
                        if "__interrupt__" in chunk:
                            outcome["kind"] = "interrupted"
            except TimeoutError:
                outcome["kind"] = "timeout"
            except Exception as err:  # noqa: BLE001
                logger.exception("agent_run_failed run=%s", segment.run_id)
                outcome.update(kind="error", error=err)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(drive())
        try:
            while (event := await queue.get()) is not None:
                if event.event == "agent_step" and event.data.get("status") != "running":
                    timeline = [s for s in timeline if s.get("id") != event.data.get("id")] + [event.data]
                yield event
            await task

            values: dict[str, Any] = {}
            if outcome["kind"] in ("done", "interrupted", "timeout"):
                values = dict((await graph.aget_state(config)).values)
            steps = values.get("steps") or timeline
            artifacts = values.get("artifacts", [])

            if outcome["kind"] == "error":
                async for event in self._fail(segment, outcome["error"], steps, metered.calls, metered.models):
                    yield event
            elif outcome["kind"] == "timeout":
                text = (
                    f"작업 시간이 너무 오래 걸려({self.config.deadline_s:.0f}초) 여기서 멈췄습니다. 지금까지 한 일:\n"
                    f"{done_labels(timeline)}\n잠시 후 다시 시도하거나 요청을 나누어 주세요."
                    if ctx.language == "ko" else
                    f"This task took too long ({self.config.deadline_s:.0f}s), so I stopped. Done so far:\n"
                    f"{done_labels(timeline)}\nPlease try again later or split the request."
                )
                async for event in self._finish(segment, ctx, text, [], timeline, artifacts, "timeout", metered):
                    yield event
            elif outcome["kind"] == "interrupted":
                async for event in self._paused(segment, ctx, values, steps, artifacts, metered):
                    yield event
            else:
                sources = [source_from_dict(s) for s in values.get("sources", [])]
                status: RunStatus = values.get("status") or "complete"
                final = values.get("final") or ""
                if leaked(values.get("canary", ""), final):
                    # The final answer contains the secret marker: block it (Step 11).
                    logger.warning("canary_leak run=%s", segment.run_id)
                    await record_security_event(
                        self.pool, "canary_leak", org_id=ctx.org_id, user_id=ctx.user_id, severity="critical",
                        details={"run_id": str(segment.run_id), "where": "agent_answer", "answer_chars": len(final)},
                    )
                    final, sources, status = safe_message(ctx.language), [], "failed"
                async for event in self._finish(segment, ctx, final, sources, steps, artifacts, status, metered):
                    yield event
        finally:
            if not task.done():
                task.cancel()  # the client went away: stop the graph (it is at a checkpoint boundary)
            if not segment.saved:
                with anyio.CancelScope(shield=True):
                    await self._save(segment, "", "stopped", [], {"status": "stopped", "steps": timeline}, None)
                    await self._update_run(segment.run_id, "stopped", timeline, metered)

    async def _paused(
        self, segment: _Segment, ctx: ToolContext, values: dict[str, Any], steps: list[dict[str, Any]],
        artifacts: list[dict[str, Any]], metered: MeteredGateway,
    ) -> AsyncIterator[ChatEvent]:
        pending = values.get("pending_action") or {}
        is_email = pending.get("type") == "send_email"
        text = (
            ("메일을 보내기 전에 확인이 필요합니다. 아래 내용을 확인하고 수정한 뒤 [보내기]를 눌러 주세요."
             if is_email else "일정을 만들기 전에 확인이 필요합니다. 아래 내용을 확인한 뒤 [만들기]를 눌러 주세요.")
            if ctx.language == "ko" else
            ("Please review the email below, edit it if needed, and press Send."
             if is_email else "Please review the event below and press Create.")
        )
        for event in self._text_events(text):
            yield event
        yield ChatEvent("citations", {"content": text, "citations": [], "mapping": {}, "uncited": False})
        approval = {
            "action_id": pending.get("action_id"), "type": pending.get("type"), "payload": pending.get("payload"),
            "expires_at": pending.get("expires_at"), "run_id": str(segment.run_id),
            "risk": pending.get("risk"),  # Step 11: the card shows a warning and needs an explicit OK
        }
        yield ChatEvent("approval_required", approval)
        agent = {"run_id": str(segment.run_id), "status": "waiting_approval", "steps": steps, "artifacts": artifacts,
                 "approval": approval, "llm_calls": metered.calls, "models": metered.models}
        await self._save(segment, text, "complete", [], agent, metered.models[-1] if metered.models else None)
        await self._update_run(segment.run_id, "waiting_approval", steps, metered)
        yield self._done(segment, "complete", agent)

    async def _finish(
        self, segment: _Segment, ctx: ToolContext, text: str, sources: list[Any], steps: list[dict[str, Any]],
        artifacts: list[dict[str, Any]], status: RunStatus, metered: MeteredGateway,
    ) -> AsyncIterator[ChatEvent]:
        result = process_citations(text, sources)
        for event in self._text_events(result.text):
            yield event
        yield ChatEvent("citations", {
            "content": result.text, "citations": [c.model_dump(mode="json") for c in result.citations],
            "mapping": {str(k): v for k, v in result.mapping.items()}, "uncited": False,
        })
        agent = {"run_id": str(segment.run_id), "status": status, "steps": steps, "artifacts": artifacts,
                 "llm_calls": metered.calls, "models": metered.models}
        await self._save(segment, result.text, "complete", [c.model_dump(mode="json") for c in result.citations], agent,
                         metered.models[-1] if metered.models else None)
        await self._update_run(segment.run_id, status, steps, metered)
        yield self._done(segment, "complete", agent, citations=result.citations)

    async def _fail(
        self, segment: _Segment, err: BaseException, steps: list[dict[str, Any]], calls: int, models: list[str],
    ) -> AsyncIterator[ChatEvent]:
        message, retryable = friendly_error(err)
        agent = {"run_id": str(segment.run_id), "status": "failed", "steps": steps, "artifacts": [],
                 "llm_calls": calls, "models": models}
        await self._save(segment, "", "error", [], {**agent, "error": f"{type(err).__name__}: {str(err)[:300]}"}, None)
        try:
            await self.store.update_run(segment.run_id, status="failed", steps=steps, llm_calls=calls, models=models,
                                        error=f"{type(err).__name__}: {str(err)[:300]}")
        except Exception:  # noqa: BLE001
            logger.exception("agent_run_update_failed run=%s", segment.run_id)
        yield ChatEvent("error", {"message": message, "retryable": retryable})

    @staticmethod
    def _text_events(text: str) -> list[ChatEvent]:
        return [ChatEvent("token", {"text": text[i : i + PIECE_CHARS]}) for i in range(0, len(text), PIECE_CHARS)]

    @staticmethod
    def _done(segment: _Segment, status: str, agent: dict[str, Any], citations: Any = None) -> ChatEvent:
        return ChatEvent("done", {
            "status": status, "model": agent["models"][-1] if agent.get("models") else None, "provider": None,
            "cache_hit": False, "uncited": False, "tokens_in": None, "tokens_out": None, "cost_usd": None,
            "latency_ms": int((time.perf_counter() - segment.started) * 1000), "timings_ms": {},
            "agent": {k: v for k, v in agent.items() if k != "artifacts"},
            "answer_language": segment.language,
        })

    async def _save(
        self, segment: _Segment, content: str, status: Any, citations: list[dict[str, Any]], agent: dict[str, Any],
        model: str | None,
    ) -> None:
        if segment.saved:
            return
        segment.saved = True
        record = AssistantRecord(
            id=segment.assistant_message_id, content=content, status=status,
            citations=[Citation.model_validate(c) for c in citations], model=model,
            latency_ms=int((time.perf_counter() - segment.started) * 1000),
            metadata={"route": "agent", "agent": agent, "answer_language": segment.language},
        )
        try:
            await self.chat_store.add_assistant_message(segment.claims, segment.conversation_id, record)
        except Exception:  # noqa: BLE001
            logger.exception("agent_message_save_failed run=%s", segment.run_id)

    async def _update_run(self, run_id: UUID, status: RunStatus, steps: list[dict[str, Any]], metered: MeteredGateway) -> None:
        try:
            await self.store.update_run(run_id, status=status, steps=steps, llm_calls=metered.calls, models=metered.models)
        except Exception:  # noqa: BLE001
            logger.exception("agent_run_update_failed run=%s", run_id)
