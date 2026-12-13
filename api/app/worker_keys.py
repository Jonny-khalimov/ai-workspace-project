"""Employee keys (직원 가입 키): how a worker joins a company.

An admin enters the worker's name, email, teams and role -> we make a short readable key
(e.g. 7KD-M4QX-9TPA), store ONLY its SHA-256 hash and EMAIL the key to that address. The admin
does not see it: getting the email proves the worker really owns the address. Only if the email
can't be sent does the response contain the key, once, so the admin can hand it over. The worker
signs up with company name + email + key. The key works only:
  * once, for 7 days (setting), until revoked,
  * for THAT email (case-insensitive) and THAT company name (normalized, see below).

Every rule lives in the database (public.find_worker_key), used twice:
  1. POST /worker-keys/check, before the account is created, for a friendly form error;
  2. the sign-up trigger, which enforces it again, so calling Supabase Auth directly with a
     bad key still fails. The trigger is the real lock; the check is only for the user.

Whatever is wrong, the user sees ONE message ("The key, email or company name is incorrect"), so
nobody can find out which keys, emails or companies exist (enumeration). The exact reason goes to
the organization's admins (app/activity.py) and to the security log.

GET    /worker-keys                 list            (admin; RLS: members see nothing)
POST   /worker-keys                 create + email  (admin)
POST   /worker-keys/{id}/reissue    "resend": revoke the old key, email a new one (admin)
DELETE /worker-keys/{id}            revoke          (admin)
POST   /worker-keys/check           pre-check       (public, rate-limited per IP and per key prefix)
POST   /worker-keys/signup-failed   the form reports a failure after the pre-check (public, same limits)

The key is never part of a URL (not in the sign-up link, not in a query string): URLs end up in
browser history, server and proxy logs and Referer headers. The invite link (app/invites.py) holds
only a public id; the worker types the key from the email, and it travels in a POST body.
"""

import hashlib
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, computed_field, field_validator

from app.activity import REASONS, email_admins_about_failure, record_activity, within_org_cap
from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from app.invites import INVITE_ID, invite_url
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, service_connection, user_connection
from core.email import EmailError, EmailSender, OutgoingEmail
from core.ratelimit import Limit, RateLimiter, configured_limits, enforce, get_rate_limiter, ip_key, limit
from core.security.events import record_security_event

router = APIRouter(prefix="/worker-keys", tags=["worker-keys"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def get_email_sender(request: Request) -> EmailSender:
    """The sender created at startup (tests replace it with a fake mailbox)."""
    sender: EmailSender = request.app.state.email_sender
    return sender


Sender = Annotated[EmailSender, Depends(get_email_sender)]

type KeyStatus = Literal["unused", "used", "expired", "revoked"]

# --- the key itself --------------------------------------------------------------------------

# No 0/O, 1/I/L: nothing a person can misread when the admin reads the key out or writes it down.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
KEY_CHARS = 11  # 3 + 4 + 4, about 54 bits of randomness
_KEY_RE = re.compile(f"^[{ALPHABET}]{{{KEY_CHARS}}}$")

INVALID = {"code": "worker_key_invalid", "message": "The key, email or company name is incorrect."}


def new_key() -> str:
    """A random key like '7KD-M4QX-9TPA' (secrets = a cryptographically secure generator)."""
    raw = "".join(secrets.choice(ALPHABET) for _ in range(KEY_CHARS))
    return f"{raw[:3]}-{raw[3:7]}-{raw[7:]}"


def canonical_key(typed: str) -> str | None:
    """What a person typed -> 'ABC-DEFG-HJKM', or None if it can't be a key.
    Forgives lower case, spaces and missing dashes. Same as public.canonical_worker_key()."""
    raw = re.sub(r"[-\s]", "", typed).upper()
    return f"{raw[:3]}-{raw[3:7]}-{raw[7:]}" if _KEY_RE.match(raw) else None


def key_hash(typed: str) -> str | None:
    """SHA-256 of the canonical key: what the database stores. Same as public.worker_key_hash()."""
    key = canonical_key(typed)
    return hashlib.sha256(key.encode("utf-8")).hexdigest() if key else None


def key_prefix(typed: str) -> str:
    """The first 3 characters: the per-prefix rate limit's bucket (an attacker guessing one
    company's keys from many IPs still shares it)."""
    key = canonical_key(typed)
    return key[:3] if key else "invalid"


# --- company names ---------------------------------------------------------------------------

_SPACES = re.compile(r"[\s ​　]+")
_COMPANY_MARKERS = ("(주)", "（주）", "㈜", "주식회사")


def normalize_company_name(name: str) -> str:
    """'(주) 에이아이  워크스페이스' == '에이아이워크스페이스 주식회사' == '㈜에이아이워크스페이스'.
    NFC (one Hangul syllable can also arrive as separate jamo, e.g. from macOS), lower case,
    no spaces, no company-form markers. Same as public.normalize_company_name()."""
    text = _SPACES.sub("", unicodedata.normalize("NFC", name).lower())
    for marker in _COMPANY_MARKERS:
        text = text.replace(marker, "")
    return text


# --- models ----------------------------------------------------------------------------------

# No , ; < > " ( ): in an email's To header they would mean more than one address.
EMAIL_PATTERN = r'^[^@\s,;<>"()]+@[^@\s,;<>"()]+\.[^@\s,;<>"()]+$'


class KeyCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    role: Literal["admin", "member"] = "member"
    team_ids: list[UUID] = Field(min_length=1, max_length=50)

    @field_validator("full_name")
    @classmethod
    def trim_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("full_name is empty")
        return value

    @field_validator("email")
    @classmethod
    def lower_email(cls, value: str) -> str:
        return value.strip().lower()


class KeyOut(BaseModel):
    id: UUID
    full_name: str
    email: str
    role: Literal["admin", "member"]
    team_ids: list[UUID]
    team_names: list[str]
    created_by_name: str | None
    used_by_name: str | None
    used_at: datetime | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    status: KeyStatus
    email_status: Literal["pending", "sent", "failed"] | None  # None = made before keys were emailed
    email_error: str | None
    emailed_at: datetime | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email_error_text(self) -> dict[str, str] | None:
        """The reason in both languages, for the admin's key list."""
        if not self.email_error:
            return None
        ko, en = REASONS.get(self.email_error, REASONS["unknown"])
        return {"ko": ko, "en": en}


class KeyCreated(BaseModel):
    key: KeyOut
    # The key itself, ONLY when the email failed (we keep just the hash, so this is the only chance).
    secret: str | None
    url: str  # the company's invite link: a public id, never the key


class CheckBody(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    email: str = Field(min_length=3, max_length=254)
    company_name: str = Field(min_length=1, max_length=200)
    invite_id: str | None = Field(default=None, max_length=64)  # from the invite link, if one was used


class SignupFailed(CheckBody):
    code: str = Field(max_length=64)  # Supabase Auth's error code


KEY_SELECT = """
    select k.id, k.full_name, k.email, k.role, k.team_ids, k.created_at, k.expires_at,
           k.revoked_at, k.used_at, k.email_status, k.email_error, k.emailed_at,
           array(select t.name from public.teams t where t.id = any(k.team_ids) order by t.name) as team_names,
           c.full_name as created_by_name, u.full_name as used_by_name,
           case when k.revoked_at is not null then 'revoked'
                when k.used_at is not null then 'used'
                when k.expires_at <= now() then 'expired'
                else 'unused' end as status
    from public.worker_keys k
    left join public.profiles c on c.id = k.created_by
    left join public.profiles u on u.id = k.used_by
"""


# --- admin endpoints -------------------------------------------------------------------------


@router.get("")
async def list_keys(user: User, pool: Pool) -> list[KeyOut]:
    """RLS: only admins see keys, only their own organization's (a member gets an empty list)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(KEY_SELECT + " order by k.created_at desc limit 200")
        return [KeyOut(**r) for r in await cur.fetchall()]


def key_email(company: str, full_name: str, key: str, link: str, expires_at: datetime) -> tuple[str, str]:
    """Subject + plain-text body, Korean first, then English. The link in it does not contain the key."""
    company, full_name = " ".join(company.split()), " ".join(full_name.split())  # no line breaks
    until = expires_at.astimezone(ZoneInfo("Asia/Seoul"))
    subject = f"[{company}] AI Workspace 직원 가입 키 / Your sign-up key"
    body = f"""{full_name} 님, 안녕하세요.

{company}에서 AI Workspace에 초대했습니다.

1. 가입 링크를 여세요: {link}
2. 이 이메일 주소와 아래 키를 입력하세요.

회사명: {company}
직원 가입 키: {key}
만료: {until:%Y-%m-%d %H:%M} (한국 시간)

이 키는 이 이메일 주소로 한 번만 쓸 수 있습니다. 다른 사람에게 알려 주지 마세요.
예상하지 못한 메일이라면 무시하셔도 됩니다.

----------------------------------------

Hello {full_name},

{company} invited you to AI Workspace.

1. Open the sign-up link: {link}
2. Enter this email address and the key below.

Company name: {company}
Your sign-up key: {key}
Expires: {until:%Y-%m-%d %H:%M} (Korea time)

The key works once and only with this email address. Do not share it.
If you didn't expect this, ignore it.
"""
    return subject, body


async def _send_key(sender: EmailSender, email: OutgoingEmail) -> str | None:
    """None = the mail server accepted it; else the reason code."""
    if sender.provider == "demo":  # it only pretends to send: the worker would wait forever
        return "email_not_configured"
    try:
        await sender.send(email)
    except EmailError as exc:
        return exc.code
    except ValueError:  # an address that can't be put in an email header
        return "email_recipient_refused"
    return None


async def _issue_key(
    user: CurrentUser, pool: DbPool, settings: Settings, sender: EmailSender, body: KeyCreate
) -> KeyCreated:
    """One new key for one person, emailed to them. Any older open key for the same email is
    revoked first, so each person has at most one key that works."""
    secret = new_key()
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "update public.worker_keys set revoked_at = now() "
            "where email = %s and revoked_at is null and used_at is null returning id",
            (body.email,),
        )
        replaced = [r["id"] for r in await cur.fetchall()]
        # The insert policy checks: I am an admin, and every team is in my organization.
        cur = await conn.execute(
            """
            insert into public.worker_keys (org_id, key_hash, full_name, email, role, team_ids, created_by, expires_at)
            values (public.current_org_id(), %s, %s, %s, %s, %s, auth.uid(), now() + %s)
            returning id, org_id, expires_at
            """,
            (key_hash(secret), body.full_name, body.email, body.role, sorted(set(body.team_ids), key=str),
             timedelta(days=min(settings.worker_key_ttl_days, 7))),
        )
        row = await cur.fetchone()
        assert row is not None
        cur = await conn.execute("select name, invite_id from public.organizations where id = %s", (row["org_id"],))
        org = await cur.fetchone()
        assert org is not None
    # The key is saved (committed) before the slow part: no transaction stays open while we send mail.
    key_id, org_id = row["id"], row["org_id"]
    for old_id in replaced:
        await record_activity(pool, "key_revoked", org_id, user_id=user.user_id, worker_key_id=old_id,
                              email=body.email, reason="replaced_by_new_key")

    link = invite_url(settings, org["invite_id"])
    subject, text = key_email(org["name"], body.full_name, secret, link, row["expires_at"])
    error = await _send_key(sender, OutgoingEmail(to=[body.email], subject=subject, body=text))
    async with service_connection(pool) as conn:  # users have no right to write these columns
        await conn.execute(
            "update public.worker_keys set email_status = %s, email_error = %s, emailed_at = now() where id = %s",
            ("failed" if error else "sent", error, key_id),
        )
    await record_activity(pool, "key_email_failed" if error else "key_emailed", org_id, user_id=user.user_id,
                          worker_key_id=key_id, email=body.email, reason=error)

    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(KEY_SELECT + " where k.id = %s", (key_id,))
        created = await cur.fetchone()
    assert created is not None
    return KeyCreated(key=KeyOut(**created), secret=secret if error else None, url=link)


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit("worker_key_create_hour"))])
async def create_key(body: KeyCreate, user: User, pool: Pool, settings: AppSettings, sender: Sender) -> KeyCreated:
    try:
        return await _issue_key(user, pool, settings, sender, body)
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.post(
    "/{key_id}/reissue", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit("worker_key_create_hour"))]
)
async def reissue_key(key_id: UUID, user: User, pool: Pool, settings: AppSettings, sender: Sender) -> KeyCreated:
    """Resend: a NEW key for the same person (the old one can't be sent again, we only have its
    hash). Teams that were deleted meanwhile are dropped; if none is left, General."""
    try:
        async with user_connection(pool, user.claims) as conn:
            cur = await conn.execute(
                """
                select k.full_name, k.email, k.role,
                       coalesce(
                         nullif(array(select t.id from public.teams t where t.id = any(k.team_ids)), '{}'),
                         array(select t.id from public.teams t where t.org_id = k.org_id and t.name = 'General')
                       ) as team_ids
                from public.worker_keys k where k.id = %s
                """,
                (key_id,),
            )
            old = await cur.fetchone()
        if old is None:  # unknown, or another organization's key (RLS hides it)
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Key not found.")
        return await _issue_key(user, pool, settings, sender, KeyCreate(**old))
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(key_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "update public.worker_keys set revoked_at = now() "
            "where id = %s and revoked_at is null and used_at is null returning org_id, email",
            (key_id,),
        )
        key = await cur.fetchone()
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Key not found or no longer open.")
    await record_activity(pool, "key_revoked", key["org_id"], user_id=user.user_id, worker_key_id=key_id,
                          email=key["email"])
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- public endpoints (no login) -------------------------------------------------------------


# find_worker_key()'s reasons -> the codes admins see (explained in app/activity.py, REASONS).
KEY_REASONS = {
    "format": "key_format", "unknown": "key_unknown", "revoked": "key_revoked", "used": "key_already_used",
    "expired": "key_expired", "email": "email_mismatch", "company": "company_mismatch",
}
# Supabase Auth's codes for a sign-up that failed AFTER the key was accepted.
SIGNUP_REASONS = {
    "weak_password": "weak_password",
    "user_already_exists": "already_registered",
    "email_exists": "already_registered",
    "over_email_send_rate_limit": "rate_limited",
    "over_request_rate_limit": "rate_limited",
    "email_send_failed": "email_send_failed",  # our form's name for "Error sending confirmation email"
}


@dataclass(frozen=True)
class CheckResult:
    reason: str  # "ok" or why not
    org_id: UUID | None  # who may be told: the key's organization, else the invite link's, else nobody
    key_id: UUID | None


async def _check(pool: DbPool, body: CheckBody) -> CheckResult:
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select reason, org_id, key_id from public.worker_key_check(%s, %s, %s)",
            (body.key, body.email, body.company_name),
        )
        row = await cur.fetchone()
        assert row is not None
        org_id = row["org_id"]
        if org_id is None and body.invite_id and INVITE_ID.match(body.invite_id):
            cur = await conn.execute("select id from public.organizations where invite_id = %s", (body.invite_id,))
            org = await cur.fetchone()
            org_id = org["id"] if org else None
    return CheckResult(row["reason"], org_id, row["key_id"])


@dataclass(frozen=True)
class SignupGuard:
    """What both public endpoints need: the rate limits and "tell the right admins"."""

    request: Request
    tasks: BackgroundTasks
    pool: Pool
    limiter: Limiter
    settings: AppSettings
    sender: Sender

    async def enforce_limits(self, body: CheckBody) -> None:
        """Per client IP, then per key prefix: many IPs guessing keys that start the same way."""
        limits = configured_limits(self.settings)
        prefix = "prefix:" + hashlib.sha256(key_prefix(body.key).encode()).hexdigest()[:16]
        try:
            await enforce(self.limiter, [limits["worker_key_check_minute"]], ip_key(self.request), pool=self.pool)
            await enforce(self.limiter, [limits["worker_key_prefix_hour"]], prefix, pool=self.pool)
        except HTTPException:
            # One event per IP and minute, not one per refused request.
            if (await self.limiter.hit(Limit("signup_limited_event", 1, 60), ip_key(self.request))).allowed:
                await self.tell_admins(await _check(self.pool, body), body, "rate_limited")
            raise

    async def tell_admins(self, result: CheckResult, body: CheckBody, reason: str, *, client: bool = False) -> None:
        if result.org_id is None or not await within_org_cap(self.limiter, self.settings, result.org_id):
            return
        await record_activity(
            self.pool, "signup_failed", result.org_id, worker_key_id=result.key_id, email=body.email, reason=reason,
            source="client" if client else "server", user_agent=self.request.headers.get("user-agent"),
        )
        self.tasks.add_task(email_admins_about_failure, self.pool, self.limiter, self.sender, self.settings,
                            result.org_id, body.email, reason)


Guard = Annotated[SignupGuard, Depends()]


@router.post("/check", status_code=status.HTTP_204_NO_CONTENT)
async def check_key(body: CheckBody, guard: Guard) -> Response:
    """The worker form calls this before creating the account. 204 = go ahead; anything wrong =
    400 with the ONE generic message. The sign-up trigger checks everything again."""
    await guard.enforce_limits(body)
    result = await _check(guard.pool, body)
    if result.reason == "ok":
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    await record_security_event(
        guard.pool, "worker_key_failed", org_id=result.org_id, severity="warning",
        details={"reason": result.reason, "email": body.email, "step": "check"},
    )
    await guard.tell_admins(result, body, KEY_REASONS[result.reason])
    # Returned, not raised: an exception would drop the background email to the admins.
    return JSONResponse({"detail": INVALID}, status.HTTP_400_BAD_REQUEST, background=guard.tasks)


@router.post("/signup-failed", status_code=status.HTTP_204_NO_CONTENT)
async def signup_failed(body: SignupFailed, guard: Guard) -> Response:
    """The key was fine but Supabase Auth refused the sign-up (weak password, email limit, ...).
    Only someone with a working key is believed, and the event says the browser reported it. If the
    key stopped working meanwhile, that is the reason, and we know it ourselves."""
    await guard.enforce_limits(body)
    result = await _check(guard.pool, body)
    if result.reason == "ok":
        await guard.tell_admins(result, body, SIGNUP_REASONS.get(body.code, "unknown"), client=True)
    else:
        await guard.tell_admins(result, body, KEY_REASONS[result.reason])
    return Response(status_code=status.HTTP_204_NO_CONTENT, background=guard.tasks)
