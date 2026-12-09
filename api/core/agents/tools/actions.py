"""Action tools: send_email and create_calendar_event. They NEVER run directly.

    model asks -> validate arguments (Pydantic) -> validate payload (allowlist, report owner)
      -> save a "pending" agent_action -> interrupt -> the user approves (maybe edits)
      -> the edited payload is validated AGAIN with the same function -> execute once

`validate_payload` is the single function used for the proposal (agent) and for the edited
payload (approve endpoint), so the user's edit can never bypass the allowlist either.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError, field_validator

from core.agents.store import ActionType, AgentStore, Claims
from core.agents.tools.base import Tool, ToolContext, ToolError, ko_en
from core.agents.tools.recipients import RecipientError, check_recipients
from core.agents.tools.report import render_report_docx
from core.email import Attachment, EmailSender, OutgoingEmail
from core.security.events import record_security_event

SEOUL = ZoneInfo("Asia/Seoul")
MAX_EVENT_HOURS = 12


class PayloadError(ValueError):
    """The payload is not allowed; the message is shown to the user / model."""


# ---- argument models (what the model fills in) ---------------------------------------------


class EmailArgs(BaseModel):
    to: list[str] = Field(min_length=1, max_length=10, description="받는 사람 이메일 주소들 (허용된 수신자 목록에서만)")
    subject: str = Field(min_length=1, max_length=200, description="메일 제목")
    body: str = Field(min_length=1, max_length=20_000, description="메일 본문 (일반 텍스트)")
    attach_report_id: str = Field(default="", description="첨부할 보고서의 report_id (없으면 빈 문자열)")


class CalendarArgs(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="일정 제목")
    start: str = Field(description="시작 시각, ISO 8601 (예: 2026-12-15T15:00:00+09:00). 한국 시간 기준")
    end: str = Field(default="", description="종료 시각, ISO 8601. 비우면 시작 + 1시간")
    attendees: list[str] = Field(default_factory=list, max_length=10, description="참석자 이메일 (허용된 수신자 목록에서만)")
    description: str = Field(default="", max_length=2000, description="일정 설명")
    send_invite: bool = Field(default=False, description="참석자에게 초대(.ics)를 메일로도 보낼지")


# ---- validated payloads (what is shown for approval and executed) --------------------------


class EmailPayload(BaseModel):
    to: list[str]
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)
    attach_report_id: UUID | None = None
    attach_report_title: str | None = None

    @field_validator("attach_report_id", mode="before")
    @classmethod
    def empty_is_none(cls, value: Any) -> Any:
        return None if value in ("", None) else value


class CalendarPayload(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    start: datetime
    end: datetime | None = None
    attendees: list[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=2000)
    send_invite: bool = False

    @field_validator("end", mode="before")
    @classmethod
    def empty_is_none(cls, value: Any) -> Any:
        return None if value in ("", None) else value


def in_seoul(value: datetime) -> datetime:
    """A time without an offset is Korean time (that is what the user meant)."""
    return value.replace(tzinfo=SEOUL) if value.tzinfo is None else value.astimezone(SEOUL)


async def validate_payload(
    type: ActionType,
    raw: dict[str, Any],
    *,
    allowed: set[str],
    max_recipients: int,
    store: AgentStore,
    claims: Claims,
) -> dict[str, Any]:
    """Check a proposed or edited payload; return it normalized (JSON-ready) or raise PayloadError."""
    try:
        if type == "send_email":
            email = EmailPayload.model_validate(raw)
            email.to = check_recipients(email.to, allowed, max_recipients=max_recipients)
            if email.attach_report_id is not None:
                report = await store.get_report(claims, email.attach_report_id)  # as the user: own reports only
                if report is None:
                    raise PayloadError("첨부할 보고서를 찾을 수 없습니다. (Report not found.)")
                email.attach_report_title = report["title"]
            return email.model_dump(mode="json")
        event = CalendarPayload.model_validate(raw)
        event.start = in_seoul(event.start)
        event.end = in_seoul(event.end) if event.end else event.start + timedelta(hours=1)
        if event.end <= event.start:
            raise PayloadError("종료 시각은 시작 시각보다 늦어야 합니다. (End must be after start.)")
        if event.end - event.start > timedelta(hours=MAX_EVENT_HOURS):
            raise PayloadError(f"일정은 최대 {MAX_EVENT_HOURS}시간입니다.")
        event.attendees = check_recipients(event.attendees, allowed, max_recipients=max_recipients, allow_empty=True)
        event.send_invite = event.send_invite and bool(event.attendees)
        return event.model_dump(mode="json")
    except ValidationError as err:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in err.errors()[:4])
        raise PayloadError(f"입력값이 올바르지 않습니다: {problems}") from err
    except RecipientError as err:
        raise PayloadError(str(err)) from err


# ---- .ics -----------------------------------------------------------------------------------


def _ics_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines longer than 75 octets continue on the next line after a space."""
    data = line.encode()
    if len(data) <= 75:
        return line
    parts, current = [], b""
    for char in line:
        encoded = char.encode()
        if len(current) + len(encoded) > (75 if not parts else 74):
            parts.append(current.decode())
            current = b""
        current += encoded
    parts.append(current.decode())
    return "\r\n ".join(parts)


def build_ics(event: dict[str, Any], *, uid: str, organizer: str | None, now: datetime | None = None) -> str:
    """An iCalendar file in Asia/Seoul time that Google Calendar, Outlook and Apple Calendar import."""
    start, end = datetime.fromisoformat(event["start"]).astimezone(SEOUL), datetime.fromisoformat(event["end"]).astimezone(SEOUL)
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//AI Workspace//Agent//KO", "CALSCALE:GREGORIAN",
        "METHOD:REQUEST" if event.get("send_invite") else "METHOD:PUBLISH",
        "BEGIN:VTIMEZONE", "TZID:Asia/Seoul", "BEGIN:STANDARD", "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0900", "TZOFFSETTO:+0900", "TZNAME:KST", "END:STANDARD", "END:VTIMEZONE",
        "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}",
        f"DTSTART;TZID=Asia/Seoul:{start.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND;TZID=Asia/Seoul:{end.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{_ics_text(event['title'])}",
    ]
    if event.get("description"):
        lines.append(f"DESCRIPTION:{_ics_text(event['description'])}")
    if organizer:
        lines.append(f"ORGANIZER:mailto:{organizer}")
    lines += [f"ATTENDEE;ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:{a}" for a in event.get("attendees", [])]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def ics_filename(event: dict[str, Any]) -> str:
    start = datetime.fromisoformat(event["start"]).astimezone(SEOUL)
    return f"event-{start.strftime('%Y%m%d-%H%M')}.ics"


# ---- execution (only after approval) ---------------------------------------------------------


async def execute_action(
    type: ActionType,
    payload: dict[str, Any],
    *,
    action_id: UUID,
    sender: EmailSender,
    store: AgentStore,
    claims: Claims,
    user_email: str | None,
) -> dict[str, Any]:
    """Send the email / build the .ics. Returns the audit `result` (no email body)."""
    if type == "send_email":
        attachments: list[Attachment] = []
        if payload.get("attach_report_id"):
            report = await store.get_report(claims, UUID(payload["attach_report_id"]))
            if report is None:
                raise PayloadError("첨부할 보고서를 찾을 수 없습니다.")
            attachments.append(Attachment(
                filename=f"{report['title'][:60]}.docx",
                content=render_report_docx(report["title"], report["sections"], report["citations"], report["markdown"]),
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ))
        message_id = await sender.send(OutgoingEmail(
            to=payload["to"], subject=payload["subject"], body=payload["body"], attachments=attachments, reply_to=user_email,
        ))
        return {"provider": sender.provider, "message_id": message_id, "recipients": len(payload["to"]),
                "attachments": [a.filename for a in attachments]}

    ics = build_ics(payload, uid=f"{action_id}@ai-workspace.local", organizer=user_email)
    filename = ics_filename(payload)
    emailed = 0
    if payload.get("send_invite") and payload.get("attendees"):
        start = datetime.fromisoformat(payload["start"]).astimezone(SEOUL)
        await sender.send(OutgoingEmail(
            to=payload["attendees"],
            subject=f"[일정] {payload['title']} ({start.strftime('%m/%d %H:%M')})",
            body=f"{payload['title']}\n{start.strftime('%Y-%m-%d %H:%M')} (한국 시간)\n\n{payload.get('description', '')}".strip(),
            attachments=[Attachment(filename=filename, content=ics.encode(), mime_type="text/calendar")],
            reply_to=user_email,
        ))
        emailed = len(payload["attendees"])
    return {"ics": ics, "filename": filename, "emailed_to": emailed, "provider": sender.provider if emailed else None}


# ---- the tools ------------------------------------------------------------------------------


CITATION_MARK = re.compile(r"\s?(\[\d{1,3}\])+")


def strip_citations(text: str) -> str:
    """'[1][2]' markers point at the chat's source list; in an email they mean nothing."""
    return CITATION_MARK.sub("", text)


def _prepare(type: ActionType) -> Any:
    async def prepare(ctx: ToolContext, args: BaseModel) -> dict[str, Any]:
        raw = args.model_dump()
        for key in ("body", "description"):
            if isinstance(raw.get(key), str):
                raw[key] = strip_citations(raw[key])
        try:
            return await validate_payload(
                type, raw, allowed=ctx.allowed_emails(), max_recipients=ctx.config.max_recipients,
                store=ctx.store, claims=ctx.claims,
            )
        except PayloadError as err:
            await log_blocked_recipients(ctx.pool, err, org_id=ctx.org_id, user_id=ctx.user_id, source="agent")
            raise ToolError(str(err)) from err

    return prepare


async def log_blocked_recipients(pool: Any, err: PayloadError, *, org_id: Any, user_id: Any, source: str) -> None:
    """A recipient outside the allowlist is a security event (often the goal of an injection)."""
    cause = err.__cause__
    if isinstance(cause, RecipientError) and cause.outside:
        await record_security_event(
            pool, "blocked_recipient", org_id=org_id, user_id=user_id,
            details={"source": source, "count": len(cause.outside),
                     "domains": sorted({a.rsplit("@", 1)[-1] for a in cause.outside})},
        )


EMAIL_TOOL = Tool(
    name="send_email",
    description=(
        "메일을 보냅니다. 실제 발송 전에 사용자가 내용을 확인하고 승인합니다. 받는 사람은 '허용된 수신자' 목록의 주소만 "
        "가능합니다. 보고서를 첨부하려면 attach_report_id에 report_id를 넣으세요."
    ),
    args=EmailArgs,
    kind="action",
    label=lambda ctx, args: ko_en(ctx, "✉️ 메일 초안 준비 중", "✉️ Preparing the email"),
    prepare=_prepare("send_email"),
)

CALENDAR_TOOL = Tool(
    name="create_calendar_event",
    description=(
        "일정(.ics 파일)을 만듭니다. 사용자가 승인한 뒤 만들어지며, send_invite=true이면 참석자에게 초대 메일도 보냅니다. "
        "시간은 한국 시간(Asia/Seoul)으로 쓰세요."
    ),
    args=CalendarArgs,
    kind="action",
    label=lambda ctx, args: ko_en(ctx, "📅 일정 준비 중", "📅 Preparing the event"),
    prepare=_prepare("create_calendar_event"),
)
