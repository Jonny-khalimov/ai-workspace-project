"""The agent loop as a LangGraph StateGraph.

            ┌──────────────────────────────┐
            ▼                              │
    START → model ──tool calls──▶ tools ───┤ (read tools run here)
              │                     │      │
              │ final answer        │ action tool (email / calendar)
              ▼                     ▼      │
             END ◀──rejected──── approve ──┘ approved: execute once, back to the model
                                  (interrupt: pause until a human decides)

- `model` calls OUR gateway (not a LangChain chat model), so fallback, limits and tracing
  keep working. Max `max_steps` model turns; then a friendly stop.
- `tools` validates every call's arguments with Pydantic before anything runs. An invalid
  call gets the error back ONCE; a second invalid call ends the run cleanly.
- `approve` calls `interrupt()`. LangGraph saves the state in the Postgres checkpointer and
  stops. POST /agent/actions/{id}/approve resumes it (even after a server restart), and the
  node runs again from its start: that is why nothing with side effects happens BEFORE
  the interrupt in that node, and execution is guarded by a "claim" in the database.

The state holds only JSON-friendly data (it is stored in the checkpoint). Everything with
power (the user's claims, the DB pool, the gateway) lives in ToolContext, captured by the
node closures when the graph is built for one request.
"""

import json
import logging
import time
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from core.agents.store import action_id_for
from core.agents.tools import ALL_TOOLS
from core.agents.tools.actions import PayloadError, execute_action
from core.agents.tools.base import Tool, ToolContext, ToolError, ToolOutput
from core.email import EmailError
from core.llm.errors import LLMError
from core.llm.types import ChatMessage, ToolCall
from core.rag.prompt import PromptSource
from core.retrieval.meeting import MeetingRef
from core.security.canary import leaked
from core.security.events import record_security_event

logger = logging.getLogger(__name__)

type AgentStatus = Literal["running", "complete", "rejected", "failed", "step_limit"]


class AgentState(TypedDict, total=False):
    tool_names: list[str]  # tools offered to the model in this run (action tools only if asked for)
    messages: list[dict[str, Any]]  # ChatMessage dumps: system, history, user, assistant, tool
    pending_calls: list[dict[str, Any]]  # tool calls of the current model turn not yet run
    pending_action: dict[str, Any] | None  # the action waiting for approval
    sources: list[dict[str, Any]]  # every source collected (global [n] numbers)
    steps: list[dict[str, Any]]  # timeline: tool, label, args summary, duration, ok / error
    artifacts: list[dict[str, Any]]  # results the UI shows (report, compare table, actions)
    model_calls: int
    validation_errors: int
    final: str | None
    status: AgentStatus
    canary: str  # Step 11: the random marker in this run's system prompt
    risk: dict[str, list[str]]  # Step 11: flagged / unscanned chunks this run has read
    # Feature 3: a button made the tool call, not the model (minutes by email). The run starts at
    # "tools", needs the same approval, and never calls the model.
    prepared: bool


# ---- (de)serialization helpers ------------------------------------------------------------


def dump_message(message: ChatMessage) -> dict[str, Any]:
    return message.model_dump(mode="json", exclude={"images"})


def source_to_dict(s: PromptSource) -> dict[str, Any]:
    return {
        "n": s.n, "chunk_id": str(s.chunk_id), "document_id": str(s.document_id), "document_title": s.document_title,
        "heading_path": list(s.heading_path), "page_start": s.page_start, "page_end": s.page_end,
        "content": s.content[:2000], "shortened": s.shortened, "flagged": s.flagged, "unscanned": s.unscanned,
        "meeting": s.meeting.model_dump(mode="json") if s.meeting else None,
    }


def source_from_dict(d: dict[str, Any]) -> PromptSource:
    return PromptSource(
        n=d["n"], chunk_id=UUID(d["chunk_id"]), document_id=UUID(d["document_id"]),
        document_title=d["document_title"], heading_path=d["heading_path"], page_start=d["page_start"],
        page_end=d["page_end"], content=d["content"], shortened=d.get("shortened", False),
        flagged=d.get("flagged", False), unscanned=d.get("unscanned", False),
        meeting=MeetingRef.model_validate(d["meeting"]) if d.get("meeting") else None,
    )


def risk_of(ctx: ToolContext) -> dict[str, list[str]]:
    return {"flagged": sorted(ctx.risk_flagged), "unscanned": sorted(ctx.risk_unscanned),
            "documents": sorted(ctx.risk_documents)}


def action_risk(risk: dict[str, list[str]]) -> dict[str, object] | None:
    """What the approval card shows; None when the run read nothing suspicious."""
    if not risk.get("flagged") and not risk.get("unscanned"):
        return None
    return {"flagged_sources": len(risk.get("flagged", [])), "unscanned_sources": len(risk.get("unscanned", [])),
            "documents": risk.get("documents", [])[:10]}


def args_summary(tool: str, args: dict[str, Any]) -> str:
    """For the timeline and the audit run: short, and never the email body."""
    if tool == "send_email":
        return f"to={len(args.get('to', []))}명, subject={str(args.get('subject', ''))[:40]}"
    safe = {k: v for k, v in args.items() if k not in ("body", "description")}
    text = json.dumps(safe, ensure_ascii=False, default=str)
    return text if len(text) <= 160 else text[:159] + "…"


def short_validation_error(err: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'root'}: {e['msg']}" for e in err.errors()[:4])


def friendly(ctx: ToolContext, ko: str, en: str) -> str:
    return ko if ctx.language == "ko" else en


def done_labels(steps: Sequence[dict[str, Any]]) -> str:
    done = [f"{'✓' if s.get('ok') else '✗'} {s.get('label', s.get('tool'))}" for s in steps]
    return "\n".join(f"- {line}" for line in done) or "- (아직 완료된 단계가 없습니다)"


# ---- the graph ----------------------------------------------------------------------------


def build_graph(ctx: ToolContext, checkpointer: BaseCheckpointSaver[Any] | None) -> CompiledStateGraph[Any, Any, Any, Any]:
    cfg = ctx.config

    def offered(state: AgentState) -> dict[str, Tool]:
        return {name: ALL_TOOLS[name] for name in state.get("tool_names", []) if name in ALL_TOOLS}

    def emit_step(step: dict[str, Any], status: Literal["running", "ok", "error"]) -> None:
        ctx.emit("agent_step", {**step, "status": status})

    # -- model: decide the next tool call(s) or write the final answer
    async def model_node(state: AgentState) -> dict[str, Any]:
        calls = state.get("model_calls", 0)
        if calls >= cfg.max_steps:
            message = friendly(
                ctx,
                f"작업 단계 한도({cfg.max_steps}단계)에 도달해 여기서 멈췄습니다. 지금까지 한 일:\n{done_labels(state.get('steps', []))}\n"
                "요청을 더 작게 나누어 다시 시도해 주세요.",
                f"I stopped at the step limit ({cfg.max_steps} steps). Done so far:\n{done_labels(state.get('steps', []))}\n"
                "Please split the request into smaller parts.",
            )
            return {"final": message, "status": "step_limit"}
        messages = [ChatMessage.model_validate(m) for m in state.get("messages", [])]
        specs = [t.spec() for t in offered(state).values()]
        response = await ctx.gateway.generate_with_tools(
            messages, specs, task="agent", temperature=cfg.temperature, max_tokens=cfg.max_tokens
        )
        assistant = ChatMessage(role="assistant", content=response.text, tool_calls=response.tool_calls)
        update: dict[str, Any] = {
            "messages": [*state.get("messages", []), dump_message(assistant)],
            "model_calls": calls + 1,
        }
        if response.tool_calls:
            update["pending_calls"] = [c.model_dump(mode="json") for c in response.tool_calls]
        else:
            update["final"] = response.text.strip() or friendly(ctx, "작업을 마쳤습니다.", "Done.")
            update["status"] = "complete"
        return update

    # -- tools: run read tools; stop at the first action tool (it needs approval)
    async def tools_node(state: AgentState) -> dict[str, Any]:
        pending = list(state.get("pending_calls", []))
        messages = list(state.get("messages", []))
        sources = list(state.get("sources", []))
        steps = list(state.get("steps", []))
        artifacts = list(state.get("artifacts", []))
        invalid = state.get("validation_errors", 0)
        tools = offered(state)
        # The run's injection risk so far (kept in the state, so it survives an approval pause).
        previous = state.get("risk") or {}
        ctx.risk_flagged.update(previous.get("flagged", []))
        ctx.risk_unscanned.update(previous.get("unscanned", []))
        ctx.risk_documents.update(previous.get("documents", []))

        def tool_message(call: ToolCall, content: str) -> None:
            text = content if len(content) <= cfg.tool_result_chars else content[: cfg.tool_result_chars] + "\n…(생략)"
            messages.append(dump_message(ChatMessage(role="tool", content=text, tool_call_id=call.id, name=call.name)))

        def result(**extra: Any) -> dict[str, Any]:
            return {"messages": messages, "sources": sources, "steps": steps, "artifacts": artifacts,
                    "validation_errors": invalid, "pending_calls": pending, "risk": risk_of(ctx), **extra}

        while pending:
            call = ToolCall.model_validate(pending.pop(0))
            tool = tools.get(call.name)
            if tool is None:
                # Includes action tools that were NOT offered for this message: code says no.
                tool_message(call, f"오류: '{call.name}' 도구는 이 요청에서 사용할 수 없습니다.")
                continue
            try:
                args = tool.args.model_validate(call.arguments)
            except ValidationError as err:
                summary = short_validation_error(err)
                step = {"id": call.id, "tool": call.name, "label": call.name, "args_summary": args_summary(call.name, call.arguments),
                        "duration_ms": 0, "ok": False, "error": f"invalid arguments: {summary}"}
                steps.append(step)
                emit_step(step, "error")
                if invalid >= 1:  # the model already had its one chance to fix its arguments
                    invalid += 1
                    pending.clear()
                    return result(final=friendly(
                        ctx, "도구 인수가 계속 올바르지 않아 작업을 중단했습니다. 요청을 조금 더 구체적으로 다시 말씀해 주세요.",
                        "The tool arguments were invalid twice, so I stopped. Please rephrase the request more specifically.",
                    ), status="failed")
                invalid += 1
                tool_message(call, f"인수 오류: {summary}. 도구 설명에 맞는 인수로 다시 호출하세요.")
                continue

            ctx.source_offset = len(sources)
            step = {"id": call.id, "tool": call.name, "label": tool.label(ctx, args),
                    "args_summary": args_summary(call.name, args.model_dump(mode="json")), "duration_ms": 0,
                    "ok": True, "error": None}

            def progress(label: str, step: dict[str, Any] = step) -> None:
                step["label"] = label
                emit_step(step, "running")

            ctx.progress = progress
            emit_step(step, "running")
            started = time.perf_counter()

            if tool.kind == "action":
                assert tool.prepare is not None
                try:
                    payload = await tool.prepare(ctx, args)
                    canary = state.get("canary", "")
                    if canary and leaked(canary, json.dumps(payload, ensure_ascii=False)):
                        # The model put its secret instructions into an email: never propose that.
                        await record_security_event(
                            ctx.pool, "canary_leak", org_id=ctx.org_id, user_id=ctx.user_id, severity="critical",
                            details={"run_id": str(ctx.run_id), "tool": call.name, "where": "action_payload"},
                        )
                        raise ToolError(friendly(ctx, "보안 검사에서 차단된 내용이 있어 이 작업을 만들 수 없습니다.",
                                                 "This action was blocked by a security check."))
                except ToolError as err:
                    step.update(ok=False, error=str(err), duration_ms=int((time.perf_counter() - started) * 1000))
                    steps.append(step)
                    emit_step(step, "error")
                    tool_message(call, f"오류: {err}")
                    continue
                risk = action_risk(risk_of(ctx))
                if risk and risk["flagged_sources"]:
                    # Not blocked (the user may still want it), but audited and shown with a warning.
                    await record_security_event(
                        ctx.pool, "injection_action", org_id=ctx.org_id, user_id=ctx.user_id,
                        details={"run_id": str(ctx.run_id), "tool": call.name, **risk},
                    )
                action = await ctx.store.create_action(
                    action_id=action_id_for(ctx.run_id, call.id), run_id=ctx.run_id, user=ctx.user(),
                    type=call.name,  # type: ignore[arg-type]
                    payload=payload, ttl=timedelta(minutes=cfg.action_ttl_minutes), risk=risk,
                )
                step.update(duration_ms=int((time.perf_counter() - started) * 1000),
                            summary=friendly(ctx, "승인 대기 중", "waiting for approval"))
                steps.append(step)
                emit_step(step, "ok")
                return result(pending_action={
                    "action_id": str(action.id), "type": action.type, "payload": action.proposed_payload,
                    "expires_at": action.expires_at.isoformat(), "tool_call_id": call.id, "tool_name": call.name,
                    "step_id": call.id, "risk": action.risk,
                })

            assert tool.run is not None
            output: ToolOutput | None = None
            try:
                output = await tool.run(ctx, args)
            except ToolError as err:
                step.update(ok=False, error=str(err))
            except LLMError as err:
                logger.warning("agent_tool_llm_error tool=%s error=%s", call.name, type(err).__name__)
                step.update(ok=False, error=friendly(ctx, "AI 모델 오류 (잠시 후 다시 시도)", "AI model error (try again later)"))
            except Exception:  # noqa: BLE001  (a broken tool must not crash the run)
                logger.exception("agent_tool_failed tool=%s", call.name)
                step.update(ok=False, error=friendly(ctx, "도구 실행 중 오류", "the tool failed"))
            step["duration_ms"] = int((time.perf_counter() - started) * 1000)
            if output is None:
                steps.append(step)
                emit_step(step, "error")
                tool_message(call, f"도구 오류: {step['error']}")
                continue
            step["summary"] = output.summary
            steps.append(step)
            emit_step(step, "ok")
            sources += [source_to_dict(s) for s in output.sources]
            if output.artifact:
                artifacts.append(output.artifact)
            ctx.emit("tool_result", {"step_id": call.id, "tool": call.name, "summary": output.summary,
                                     "artifact": output.artifact})
            tool_message(call, output.content)
        if state.get("prepared"):  # the action was refused (e.g. recipient not allowed): say why
            return result(final=next((s["error"] for s in reversed(steps) if s.get("error")), "") or
                          friendly(ctx, "작업을 만들 수 없습니다.", "The action could not be created."), status="failed")
        return result()

    # -- approve: pause for the human, then execute exactly once
    async def approve_node(state: AgentState) -> dict[str, Any]:
        pending = state.get("pending_action") or {}
        # Nothing with side effects may happen before this line: the node re-runs on resume.
        interrupt({"action_id": pending.get("action_id"), "type": pending.get("type"),
                   "payload": pending.get("payload"), "expires_at": pending.get("expires_at")})

        action_id = UUID(pending["action_id"])
        action = await ctx.store.get_action(ctx.claims, action_id)  # as the user (RLS)
        status = action.effective_status() if action else "rejected"
        messages = list(state.get("messages", []))
        steps = list(state.get("steps", []))
        artifacts = list(state.get("artifacts", []))
        call_id, tool_name = pending["tool_call_id"], pending["tool_name"]

        def tool_message(content: str) -> None:
            messages.append(dump_message(ChatMessage(role="tool", content=content, tool_call_id=call_id, name=tool_name)))

        if action is None or status in ("rejected", "expired"):
            if status == "expired" and action is not None:
                await ctx.store.decide_action(action_id, ctx.user_id, "expired")
            final = friendly(
                ctx,
                "승인 시간이 지나 요청을 취소했습니다." if status == "expired" else "요청하신 작업을 취소했습니다. 메일/일정은 실행되지 않았습니다.",
                "The approval expired, so nothing was done." if status == "expired" else "Cancelled. Nothing was sent or created.",
            )
            tool_message(f"사용자가 승인하지 않았습니다 ({status}). 실행하지 않았습니다.")
            artifacts.append({"kind": "action", "action_id": str(action_id), "type": pending["type"], "status": status})
            return {"messages": messages, "artifacts": artifacts, "pending_action": None, "pending_calls": [],
                    "final": final, "status": "rejected"}

        step = {"id": f"{call_id}:run", "tool": tool_name, "args_summary": "",
                "label": friendly(ctx, "✉️ 메일 보내는 중" if tool_name == "send_email" else "📅 일정 만드는 중",
                                  "✉️ Sending the email" if tool_name == "send_email" else "📅 Creating the event"),
                "duration_ms": 0, "ok": True, "error": None}
        emit_step(step, "running")
        started = time.perf_counter()
        payload = await ctx.store.claim_execution(action_id, ctx.user_id)
        result: dict[str, Any] | None = None
        error: str | None = None
        if payload is None:
            # Already executed (this step re-ran after a crash): report what happened, don't send again.
            fresh = await ctx.store.get_action(ctx.claims, action_id)
            result, error = (fresh.result, fresh.error) if fresh else (None, "action not found")
        else:
            try:
                result = await execute_action(
                    pending["type"], payload, action_id=action_id, sender=ctx.email, store=ctx.store,
                    claims=ctx.claims, user_email=ctx.user_email,
                )
                await ctx.store.finish_action(action_id, ok=True, result=result)
            except (EmailError, PayloadError) as err:
                error = str(err)
                await ctx.store.finish_action(action_id, ok=False, error=error)
            except Exception as err:  # noqa: BLE001
                logger.exception("agent_action_failed action=%s", action_id)
                error = friendly(ctx, "실행 중 오류가 발생했습니다.", "Something went wrong while executing.")
                await ctx.store.finish_action(action_id, ok=False, error=f"{type(err).__name__}")
        step.update(duration_ms=int((time.perf_counter() - started) * 1000), ok=error is None, error=error)
        steps.append(step)
        emit_step(step, "ok" if error is None else "error")
        public_result = {k: v for k, v in (result or {}).items() if k != "ics"}
        artifacts.append({"kind": "action", "action_id": str(action_id), "type": pending["type"],
                          "status": "executed" if error is None else "failed", "result": public_result, "error": error})
        ctx.emit("tool_result", {"step_id": step["id"], "tool": tool_name, "summary": error or "ok",
                                 "artifact": artifacts[-1]})
        if error is None:
            final_payload = payload or (action.final_payload if action else {}) or {}
            if pending["type"] == "send_email":
                tool_message(f"메일을 보냈습니다. 받는 사람: {', '.join(final_payload.get('to', []))}, "
                             f"제목: {final_payload.get('subject', '')}")
            else:
                tool_message(f"일정 파일({public_result.get('filename')})을 만들었습니다. 초대 메일 발송: "
                             f"{public_result.get('emailed_to', 0)}명. 답변에서는 사용자에게 직접 말하듯 "
                             "'위 카드의 [.ics 다운로드] 버튼으로 캘린더에 추가할 수 있습니다'라고 안내하세요.")
        else:
            tool_message(f"실행하지 못했습니다: {error}")
        update: dict[str, Any] = {"messages": messages, "steps": steps, "artifacts": artifacts, "pending_action": None}
        if state.get("prepared"):
            is_email = pending["type"] == "send_email"
            update["status"] = "complete" if error is None else "failed"
            update["final"] = error or (
                friendly(ctx, "메일을 보냈습니다.", "The email was sent.") if is_email else
                friendly(ctx, "일정 파일을 만들었습니다.", "The calendar file is ready."))
        return update

    # -- routing
    def after_start(state: AgentState) -> str:
        return "tools" if state.get("prepared") else "model"

    def after_model(state: AgentState) -> str:
        return END if state.get("final") else "tools"

    def after_tools(state: AgentState) -> str:
        if state.get("final"):
            return END
        return "approve" if state.get("pending_action") else "model"

    def after_approve(state: AgentState) -> str:
        if state.get("final"):
            return END
        return "tools" if state.get("pending_calls") else "model"

    graph = StateGraph(AgentState)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    graph.add_node("approve", approve_node)
    graph.add_conditional_edges(START, after_start, ["model", "tools"])
    graph.add_conditional_edges("model", after_model, ["tools", END])
    graph.add_conditional_edges("tools", after_tools, ["approve", "model", END])
    graph.add_conditional_edges("approve", after_approve, ["tools", "model", END])
    return graph.compile(checkpointer=checkpointer)
