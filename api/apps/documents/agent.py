"""Agent API (login required): human approval, downloads, recipients, email mode.

POST /agent/actions/{id}/approve  {edited_payload?}  -> text/event-stream (the rest of the run)
POST /agent/actions/{id}/reject                      -> text/event-stream (a short "cancelled")
GET  /agent/actions/{id}                             -> the action (audit view, effective status)
GET  /agent/actions/{id}/ics                         -> the calendar file of an executed event
GET  /agent/reports/{id}/docx                        -> the report as Word
GET  /agent/recipients                               -> allowed recipients (org members)
GET  /agent/settings                                 -> email mode (Mailpit local / Resend)

Every lookup runs AS THE USER: another user's action is "not found" (404), so it can never
be approved by them. The edited payload goes through the SAME validation as the agent's
proposal (allowlist, max recipients, report ownership).
"""

import logging
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import Settings, get_settings
from apps.documents.sse import events_until_disconnect
from apps.documents.search import get_search_state
from core.agents.service import AgentService
from core.agents.store import ActionRecord, AgentStore
from core.agents.tools.actions import PayloadError, log_blocked_recipients, validate_payload
from core.agents.tools.base import AgentConfig
from core.agents.tools.report import render_report_docx
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.rag.store import PgChatStore
from core.retrieval.search import HybridSearcher, SearchConfig, SearchState

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agent", tags=["agent"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


class ApproveRequest(BaseModel):
    edited_payload: dict[str, Any] | None = None
    # Step 11: required when the run read flagged/unscanned document text (action.risk is set).
    acknowledge_risk: bool = False


class ActionOut(BaseModel):
    id: UUID
    run_id: UUID
    type: Literal["send_email", "create_calendar_event"]
    status: Literal["pending", "approved", "rejected", "expired", "executed", "failed"]
    proposed_payload: dict[str, Any]
    final_payload: dict[str, Any] | None
    expires_at: datetime
    decided_at: datetime | None
    executed_at: datetime | None
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    risk: dict[str, Any] | None = None


class Recipient(BaseModel):
    user_id: UUID
    full_name: str | None
    email: str
    is_me: bool


class AgentSettingsOut(BaseModel):
    email_provider: Literal["mailpit", "smtp", "resend", "demo"]
    email_from: str
    mailpit_url: str | None


def get_agent_store(pool: Pool) -> AgentStore:
    return AgentStore(pool)


def get_agent_service(
    request: Request,
    pool: Pool,
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    state: Annotated[SearchState, Depends(get_search_state)],
) -> AgentService:
    search_config = SearchConfig.from_settings(settings)
    return AgentService(
        pool=pool,
        gateway=gateway,
        # The agent's searcher uses the run's metered gateway, so search LLM calls are counted too.
        searcher_factory=lambda gw: HybridSearcher(pool, gw, search_config, state),
        checkpointer=request.app.state.agent_checkpointer,
        email=request.app.state.email_sender,
        chat_store=PgChatStore(pool),
        config=AgentConfig.from_settings(settings),
    )


def action_out(action: ActionRecord) -> ActionOut:
    result = dict(action.result) if action.result else None
    if result:
        result.pop("ics", None)  # downloaded separately
    return ActionOut(
        id=action.id, run_id=action.run_id, type=action.type, status=action.effective_status(),
        proposed_payload=action.proposed_payload, final_payload=action.final_payload, expires_at=action.expires_at,
        decided_at=action.decided_at, executed_at=action.executed_at, result=result, error=action.error,
        created_at=action.created_at, risk=action.risk,
    )


async def pending_action(store: AgentStore, user: CurrentUser, action_id: UUID) -> ActionRecord:
    """The user's own action, still pending and not expired; otherwise a clear HTTP error."""
    action = await store.get_action(user.claims, action_id)
    if action is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Action not found.")
    state = action.effective_status()
    if state == "expired":
        if action.status == "pending":
            await store.decide_action(action.id, user.user_id, "expired")
        raise HTTPException(status.HTTP_410_GONE, {"message": "이 요청은 만료되었습니다. 다시 요청해 주세요.", "code": "expired"})
    if state != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": f"이미 처리된 요청입니다 ({state}).", "code": state})
    return action


@router.post("/actions/{action_id}/approve")
async def approve_action(
    action_id: UUID,
    body: ApproveRequest,
    user: User,
    store: Annotated[AgentStore, Depends(get_agent_store)],
    service: Annotated[AgentService, Depends(get_agent_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> StreamingResponse:
    action = await pending_action(store, user, action_id)
    if action.risk and not body.acknowledge_risk:
        # The run read text that tried to instruct the AI (or was not scanned yet): a plain
        # "approve" is not enough, the user must confirm they saw the warning.
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "code": "risk_ack_required",
            "message": "이 작업은 의심스러운 문서 내용을 읽은 뒤 만들어졌습니다. 경고를 확인하고 다시 승인해 주세요.",
        })
    members = await store.members(user.claims)
    allowed = {m.email.lower() for m in members} | ({user.email.lower()} if user.email else set())
    raw = body.edited_payload if body.edited_payload is not None else action.proposed_payload
    try:
        final = await validate_payload(
            action.type, raw, allowed=allowed, max_recipients=settings.agent_max_recipients, store=store,
            claims=user.claims,
        )
    except PayloadError as err:
        await log_blocked_recipients(store.pool, err, org_id=None, user_id=user.user_id, source="approval_edit")
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"message": str(err), "code": "invalid_payload"}) from err
    if not await store.decide_action(action.id, user.user_id, "approved", final):
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": "이미 처리되었거나 만료된 요청입니다.", "code": "conflict"})
    logger.info("agent_action_approved action=%s type=%s edited=%s risk_acknowledged=%s", action.id, action.type,
                body.edited_payload is not None, bool(action.risk))
    return StreamingResponse(
        events_until_disconnect(service.resume(user.claims, action)), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.post("/actions/{action_id}/reject")
async def reject_action(
    action_id: UUID,
    user: User,
    store: Annotated[AgentStore, Depends(get_agent_store)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> StreamingResponse:
    action = await pending_action(store, user, action_id)
    if not await store.decide_action(action.id, user.user_id, "rejected"):
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": "이미 처리되었거나 만료된 요청입니다.", "code": "conflict"})
    logger.info("agent_action_rejected action=%s type=%s", action.id, action.type)
    return StreamingResponse(
        events_until_disconnect(service.resume(user.claims, action)), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/actions/{action_id}")
async def read_action(action_id: UUID, user: User, store: Annotated[AgentStore, Depends(get_agent_store)]) -> ActionOut:
    action = await store.get_action(user.claims, action_id)
    if action is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Action not found.")
    return action_out(action)


def attachment_headers(filename: str) -> dict[str, str]:
    # RFC 5987: non-ASCII (Korean) file names need filename*=UTF-8''...
    return {"Content-Disposition": f"attachment; filename=\"download\"; filename*=UTF-8''{quote(filename)}"}


@router.get("/actions/{action_id}/ics")
async def download_ics(action_id: UUID, user: User, store: Annotated[AgentStore, Depends(get_agent_store)]) -> Response:
    action = await store.get_action(user.claims, action_id)
    if action is None or action.type != "create_calendar_event":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found.")
    if action.status != "executed" or not action.result or "ics" not in action.result:
        raise HTTPException(status.HTTP_409_CONFLICT, "The event has not been created yet.")
    return Response(
        content=action.result["ics"], media_type="text/calendar; charset=utf-8",
        headers=attachment_headers(action.result.get("filename", "event.ics")),
    )


@router.get("/reports/{report_id}/docx")
async def download_report(report_id: UUID, user: User, store: Annotated[AgentStore, Depends(get_agent_store)]) -> Response:
    report = await store.get_report(user.claims, report_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    data = render_report_docx(report["title"], report["sections"], report["citations"], report["markdown"])
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=attachment_headers(f"{report['title'][:80]}.docx"),
    )


@router.get("/recipients")
async def recipients(user: User, store: Annotated[AgentStore, Depends(get_agent_store)]) -> list[Recipient]:
    members = await store.members(user.claims)
    return [Recipient(user_id=m.user_id, full_name=m.full_name, email=m.email, is_me=m.user_id == user.user_id)
            for m in members]


@router.get("/settings")
def agent_settings(_: User, settings: Annotated[Settings, Depends(get_settings)]) -> AgentSettingsOut:
    return AgentSettingsOut(
        email_provider=settings.email_provider,
        email_from=settings.email_from,
        mailpit_url=settings.mailpit_url if settings.email_provider == "mailpit" else None,
    )
