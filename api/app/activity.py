"""Activity notifications: what people see under the bell. Admins: their organization's sign-ups,
logins and keys. Everyone: their own work (meetings and applicants, processed / failed), written by
apps/meetings/worker.py and apps/hiring/worker.py.

Who writes which event (see also the migration 20261217120000_invite_links_activity.sql):

  database triggers   member_signed_up (sign-up trigger), member_logged_in (auth.sessions trigger):
                      they can't be skipped or faked by a browser
  this API            signup_failed, key_*, member_deleted_profile, member_logged_out (valid token needed)
  the browser         login_failed: login happens between the browser and Supabase Auth, so we only
                      hear about a failure if our login page tells us. Stored with source="client".

Attribution (who may see a failure):
  * failed sign-up: the organization that issued the key; if there is no such key, the one whose
    invite link was used; otherwise nobody (security log only)
  * failed login: the organization of the member with that email; unknown email = security log only

The person at the keyboard never learns the reason or whether an email exists: the public
endpoints always answer 204, and the lookup runs AFTER the answer is sent (no timing hint).

POST /activity/login-failed   public, rate-limited per IP
POST /activity/logout         any logged-in user
GET  /activity                events with filters (admin: the organization's; everyone: their own meetings')
GET  /activity/unread         number for the bell
POST /activity/read           mark all as read
GET/PATCH /activity/settings  admin: email me about failed sign-ups
"""

import logging
import re
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response, status
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.teams import require_admin
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, service_connection, user_connection
from core.email import EmailError, EmailSender, OutgoingEmail
from core.observability.request_context import get_request_id
from core.ratelimit import RateLimiter, configured_limits, get_rate_limiter, limit, limit_by_ip
from core.security.events import record_security_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/activity", tags=["activity"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]
AppSettings = Annotated[Settings, Depends(get_settings)]

type ActivityType = Literal[
    "member_signed_up", "member_logged_in", "member_logged_out", "member_deleted_profile",
    "signup_failed", "login_failed", "key_emailed", "key_email_failed", "key_revoked",
    "meeting_processed", "meeting_failed", "applicants_processed", "applicants_failed",
]
type Source = Literal["server", "client"]  # "database" is written by the triggers only

# Reason code -> (Korean, English) explanation. The only place these texts live: the web app and
# the optional admin email both use them.
REASONS: dict[str, tuple[str, str]] = {
    "key_format": ("입력한 값이 키 형식이 아닙니다.", "What was typed is not a valid key format."),
    "key_unknown": ("존재하지 않는 키입니다. 오타일 수 있습니다.", "No such key exists. It may be a typo."),
    "key_expired": ("키가 만료되었습니다. 키를 다시 보내세요.", "The key has expired. Resend a new key."),
    "key_revoked": ("취소되었거나 새 키로 교체된 키입니다. 가장 최근 메일의 키를 써야 합니다.",
                    "The key was revoked or replaced. Only the key in the newest email works."),
    "key_already_used": ("이미 가입에 사용된 키입니다.", "The key was already used to sign up."),
    "email_mismatch": ("키를 받은 이메일과 다른 이메일로 가입하려고 했습니다.",
                       "They used a different email than the one the key was sent to."),
    "company_mismatch": ("입력한 회사명이 우리 회사명과 다릅니다.", "The company name they typed does not match yours."),
    "email_not_confirmed": ("가입 후 이메일 인증 링크를 아직 누르지 않았습니다.",
                            "They have not clicked the confirmation link in their email yet."),
    "invalid_password": ("비밀번호가 틀렸습니다.", "The password was wrong."),
    "weak_password": ("비밀번호가 규칙(8자 이상, 영문자와 숫자)에 맞지 않습니다.",
                      "The password does not meet the rules (8+ characters, letters and digits)."),
    "already_registered": ("이미 가입된 이메일입니다.", "This email already has an account."),
    "rate_limited": ("짧은 시간에 너무 많이 시도했습니다.", "Too many attempts in a short time."),
    "email_send_failed": ("메일을 보내지 못했습니다.", "The email could not be sent."),
    "email_auth_failed": ("메일 서버 로그인에 실패했습니다. SMTP 계정과 앱 비밀번호를 확인하세요.",
                          "The mail server refused our login. Check the SMTP user and App Password."),
    "email_recipient_refused": ("메일 서버가 받는 사람 주소를 거절했습니다. 주소를 확인하세요.",
                                "The mail server refused the recipient's address. Check it for typos."),
    "email_server_unreachable": ("메일 서버에 연결할 수 없습니다.", "The mail server could not be reached."),
    "email_limit_reached": ("메일 서버의 발송 한도에 도달했습니다.", "The mail server's sending limit was reached."),
    "email_not_configured": ("메일 발송이 설정되지 않았습니다(데모 모드).", "Sending email is not set up (demo mode)."),
    "replaced_by_new_key": ("새 키를 보내면서 이전 키가 자동으로 취소되었습니다.",
                            "Revoked automatically because a new key was issued."),
    # Meetings (Feature 3): why a recording could not be processed.
    "audio_wrong_type": ("파일 내용이 지원하는 오디오 형식이 아닙니다(m4a, mp3, wav, webm, ogg).",
                         "The file's content is not a supported audio format (m4a, mp3, wav, webm, ogg)."),
    "audio_unreadable": ("오디오 파일이 손상되어 읽을 수 없습니다.", "The audio file is damaged and can't be read."),
    "audio_empty": ("녹음에 소리가 없습니다.", "The recording contains no sound."),
    "audio_too_big": ("파일이 최대 크기보다 큽니다.", "The file is bigger than the maximum size."),
    "audio_too_long": ("녹음이 최대 길이보다 깁니다. 나누어 올려 주세요.",
                       "The recording is longer than the maximum. Please split it."),
    "audio_missing": ("오디오 파일을 찾을 수 없습니다.", "The audio file could not be found."),
    "audio_download_failed": ("저장된 오디오를 불러오지 못했습니다. 다시 시도해 주세요.",
                              "The stored audio could not be loaded. Please try again."),
    "audio_timeout": ("오디오 변환이 너무 오래 걸렸습니다.", "Converting the audio took too long."),
    "ffmpeg_missing": ("서버에 오디오 변환 프로그램(ffmpeg)이 없습니다. 관리자에게 알려 주세요.",
                       "The server has no audio converter (ffmpeg). Please tell your administrator."),
    "no_speech": ("녹음에서 말소리를 찾지 못했습니다.", "No speech was found in the recording."),
    "stt_failed": ("음성 인식 서비스를 사용할 수 없습니다. 나중에 다시 시도해 주세요.",
                   "The speech-to-text service is not available. Please try again later."),
    "ai_failed": ("AI 모델이 응답하지 않았습니다. 나중에 다시 시도해 주세요.",
                  "The AI models did not answer. Please try again later."),
    "no_access": ("만든 사람이 더 이상 이 회의에 접근할 수 없습니다.", "Its creator can no longer access this meeting."),
    "unexpected": ("예상하지 못한 오류가 발생했습니다. 다시 시도해 주세요.", "An unexpected error occurred. Please try again."),
    "unknown": ("원인을 확인하지 못했습니다.", "The cause could not be determined."),
}


# --- helpers ---------------------------------------------------------------------------------


def mask_email(email: str) -> str:
    """hong@example.com -> h***@example.com. Works for any characters before the @."""
    local, at, domain = email.strip().lower().rpartition("@")
    return f"{local[:1]}***@{domain}" if at and local else "***"


_BROWSERS = (("Edg", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Whale", "Whale"), ("OPR", "Opera"),
             ("CriOS", "Chrome"), ("FxiOS", "Firefox"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Safari", "Safari"))
_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
            ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux"))


def device_summary(user_agent: str | None) -> str | None:
    """'Chrome · macOS'. The order matters: Edge also says Chrome, and Chrome also says Safari."""
    if not user_agent:
        return None
    browser = next((name for token, name in _BROWSERS if re.search(rf"\b{token}/", user_agent)), None)
    system = next((name for token, name in _SYSTEMS if token in user_agent), None)
    return " · ".join(p for p in (browser, system) if p) or None


async def record_activity(
    pool: DbPool,
    type_: ActivityType,
    org_id: UUID,
    *,
    user_id: UUID | None = None,
    worker_key_id: UUID | None = None,
    email: str | None = None,
    reason: str | None = None,
    source: Source = "server",
    user_agent: str | None = None,
    meeting_id: UUID | None = None,
    opening_id: UUID | None = None,
) -> None:
    """Store one event. `email` is masked here. Never raises: a notification must not break the request."""
    try:
        async with service_connection(pool) as conn:
            await conn.execute(
                """
                insert into public.activity_events
                  (org_id, type, user_id, worker_key_id, email, reason, source, user_agent, request_id, meeting_id, opening_id)
                values (%s, %s, (select id from public.profiles where id = %s),
                        (select id from public.worker_keys where id = %s), %s, %s, %s, %s, %s,
                        (select id from public.meetings where id = %s), (select id from public.job_openings where id = %s))
                """,
                (org_id, type_, user_id, worker_key_id, mask_email(email)[:254] if email else None, reason, source,
                 (user_agent or "")[:300] or None, get_request_id(), meeting_id, opening_id),
            )
    except Exception:  # noqa: BLE001
        logger.exception("activity_write_failed type=%s", type_)


async def within_org_cap(limiter: RateLimiter, settings: Settings, org_id: UUID) -> bool:
    """False once an organization got its maximum of failure events this hour (flood protection)."""
    return (await limiter.hit(configured_limits(settings)["activity_failures_hour"], f"org:{org_id}")).allowed


async def email_admins_about_failure(
    pool: DbPool, limiter: RateLimiter, sender: EmailSender, settings: Settings,
    org_id: UUID, email: str, reason: str,
) -> None:
    """Optional (organizations.notify_failed_signups, off by default) and at most a few per hour."""
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            """
            select u.email::text as email from public.organizations o
            join public.profiles p on p.org_id = o.id and p.role = 'admin'
            join auth.users u on u.id = p.id
            where o.id = %s and o.notify_failed_signups and u.email is not null
            """,
            (org_id,),
        )
        admins = [r["email"] for r in await cur.fetchall()]
    if not admins:
        return
    if not (await limiter.hit(configured_limits(settings)["failed_signup_email_hour"], f"org:{org_id}")).allowed:
        return
    ko, en = REASONS.get(reason, REASONS["unknown"])
    link = f"{settings.app_url.rstrip('/')}/workspace/activity"
    body = (
        f"직원 가입에 실패했습니다.\n이메일: {mask_email(email)}\n이유: {ko}\n\n"
        f"An employee sign-up failed.\nEmail: {mask_email(email)}\nReason: {en}\n\n{link}\n"
    )
    for address in admins:  # one mail each: admins don't see each other's address
        try:
            await sender.send(OutgoingEmail(to=[address], subject="[AI Workspace] 직원 가입 실패 / Sign-up failed", body=body))
        except EmailError as exc:
            logger.warning("failed_signup_email_not_sent code=%s", exc.code)


# --- reports from the web app ----------------------------------------------------------------


class LoginFailed(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(max_length=64)  # Supabase Auth's error code, e.g. "invalid_credentials"


LOGIN_REASONS = {
    "invalid_credentials": "invalid_password",
    "email_not_confirmed": "email_not_confirmed",
    "over_request_rate_limit": "rate_limited",
}


async def _store_login_failure(
    pool: DbPool, limiter: RateLimiter, settings: Settings, body: LoginFailed, user_agent: str | None
) -> None:
    reason = LOGIN_REASONS.get(body.code, "unknown")
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select p.id, p.org_id, u.email_confirmed_at is not null as confirmed "
            "from auth.users u join public.profiles p on p.id = u.id where lower(u.email) = %s",
            (body.email.strip().lower(),),
        )
        member = await cur.fetchone()
    if member is None:
        # Nobody's member: no organization is told, only the operator's security log.
        await record_security_event(pool, "login_failed", severity="info",
                                    details={"reason": "unknown_email", "email": mask_email(body.email)})
        return
    if reason == "email_not_confirmed" and member["confirmed"]:
        reason = "unknown"  # the one claim we can check, and it is false
    if await within_org_cap(limiter, settings, member["org_id"]):
        await record_activity(pool, "login_failed", member["org_id"], user_id=member["id"], reason=reason,
                              source="client", user_agent=user_agent)


@router.post("/login-failed", status_code=status.HTTP_204_NO_CONTENT,
             dependencies=[Depends(limit_by_ip("auth_report_minute"))])
async def login_failed(
    body: LoginFailed, request: Request, tasks: BackgroundTasks, pool: Pool, limiter: Limiter, settings: AppSettings
) -> Response:
    tasks.add_task(_store_login_failure, pool, limiter, settings, body, request.headers.get("user-agent"))
    return Response(status_code=status.HTTP_204_NO_CONTENT, background=tasks)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(limit("logout_report_minute"))])
async def logged_out(user: User, request: Request, pool: Pool) -> Response:
    """The web app calls this right before signing out, so the token is still valid: it proves who it is."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select org_id from public.profiles where id = auth.uid()")
        me = await cur.fetchone()
    if me is not None:
        await record_activity(pool, "member_logged_out", me["org_id"], user_id=user.user_id,
                              user_agent=request.headers.get("user-agent"))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- admin: reading --------------------------------------------------------------------------


class ActivityOut(BaseModel):
    id: UUID
    created_at: datetime
    type: ActivityType
    failed: bool
    unread: bool
    user_id: UUID | None
    name: str | None  # the member, or the person the key was made for
    actor_name: str | None  # key events: the admin who did it
    email: str | None  # full for members, masked for everyone else
    reason: str | None
    reason_ko: str | None
    reason_en: str | None
    source: Literal["server", "database", "client"]
    device: str | None
    request_id: str | None
    meeting_id: UUID | None = None  # meeting events: what to open
    meeting_title: str | None = None
    opening_id: UUID | None = None  # applicant events
    opening_title: str | None = None


class ActivityPage(BaseModel):
    total: int
    items: list[ActivityOut]


# Unread = newer than my "mark all as read". My own logins are not news to me; failures always are.
UNREAD = """(e.created_at > (select activity_read_at from public.profiles where id = auth.uid())
             and (e.failed or e.type in ('meeting_processed', 'applicants_processed') or e.user_id is distinct from auth.uid()))"""


@router.get("")
async def list_activity(
    user: User,
    pool: Pool,
    type_: Annotated[ActivityType | None, Query(alias="type")] = None,
    user_id: UUID | None = None,
    result: Literal["ok", "failed"] | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    limit_: Annotated[int, Query(alias="limit", ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> ActivityPage:
    """Runs as the user. RLS: admins get their organization's events, and everybody (admins too) only
    their OWN meetings' events. `from`/`to` are Korean days, inclusive."""
    where = """
        where (%(type)s::text is null or e.type = %(type)s)
          and (%(user_id)s::uuid is null or e.user_id = %(user_id)s)
          and (%(failed)s::boolean is null or e.failed = %(failed)s)
          and (%(from)s::date is null or e.created_at >= %(from)s::date::timestamp at time zone 'Asia/Seoul')
          and (%(to)s::date is null or e.created_at < (%(to)s::date + 1)::timestamp at time zone 'Asia/Seoul')
    """
    params = {"type": type_, "user_id": user_id, "failed": None if result is None else result == "failed",
              "from": from_, "to": to, "limit": limit_, "offset": offset}
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(f"select count(*) as n from public.activity_events e {where}", params)
        row = await cur.fetchone()
        cur = await conn.execute(
            f"""
            select e.id, e.created_at, e.type, e.failed, {UNREAD} as unread, e.user_id, e.reason, e.source,
                   e.meeting_id, mt.title as meeting_title, e.opening_id, jo.title as opening_title,
                   e.user_agent, e.request_id, coalesce(e.email, m.email) as email,
                   case when e.type like 'key\\_%%' then k.full_name else coalesce(m.full_name, k.full_name) end as name,
                   case when e.type like 'key\\_%%' then m.full_name end as actor_name
            from public.activity_events e
            left join public.org_member_emails() m on m.user_id = e.user_id
            left join public.worker_keys k on k.id = e.worker_key_id
            left join public.meetings mt on mt.id = e.meeting_id
            left join public.job_openings jo on jo.id = e.opening_id
            {where}
            order by e.created_at desc, e.id limit %(limit)s offset %(offset)s
            """,
            params,
        )
        rows = await cur.fetchall()
    items = []
    for r in rows:
        ko, en = REASONS.get(r["reason"], REASONS["unknown"]) if r["reason"] else (None, None)
        device = device_summary(r.pop("user_agent"))
        items.append(ActivityOut(**r, reason_ko=ko, reason_en=en, device=device))
    return ActivityPage(total=int(row["n"]) if row else 0, items=items)


class Unread(BaseModel):
    count: int


@router.get("/unread")
async def unread(user: User, pool: Pool) -> Unread:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(f"select count(*) as n from public.activity_events e where {UNREAD}")
        row = await cur.fetchone()
    return Unread(count=int(row["n"]) if row else 0)


@router.post("/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_read(user: User, pool: Pool) -> Response:
    """Only for me: everybody has their own unread count."""
    async with user_connection(pool, user.claims) as conn:
        await conn.execute("update public.profiles set activity_read_at = now() where id = auth.uid()")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class ActivitySettings(BaseModel):
    notify_failed_signups: bool


@router.get("/settings")
async def read_settings(user: User, pool: Pool) -> ActivitySettings:
    async with user_connection(pool, user.claims) as conn:
        await require_admin(conn)
        cur = await conn.execute(
            "select notify_failed_signups from public.organizations where id = public.current_org_id()")
        row = await cur.fetchone()
    return ActivitySettings(notify_failed_signups=bool(row and row["notify_failed_signups"]))


@router.patch("/settings")
async def update_settings(body: ActivitySettings, user: User, pool: Pool) -> ActivitySettings:
    async with user_connection(pool, user.claims) as conn:
        await require_admin(conn)
        await conn.execute(
            "update public.organizations set notify_failed_signups = %s where id = public.current_org_id()",
            (body.notify_failed_signups,),
        )
    return body
