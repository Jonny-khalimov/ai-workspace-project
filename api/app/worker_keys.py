"""Employee keys (직원 가입 키): how a worker joins a company.

An admin enters the worker's name, email, teams and role -> we make a short readable key
(e.g. 7KD-M4QX-9TPA), store ONLY its SHA-256 hash, and show the key once. The worker signs up on
the "Join as an employee" form with company name + email + key. The key works only:
  * once, for 7 days (setting), until revoked,
  * for THAT email (case-insensitive) and THAT company name (normalized, see below).

Every rule lives in the database (public.find_worker_key), used twice:
  1. POST /worker-keys/check, before the account is created, for a friendly form error;
  2. the sign-up trigger, which enforces it again, so calling Supabase Auth directly with a
     bad key still fails. The trigger is the real lock; the check is only for the user.

Whatever is wrong, the user sees ONE message ("The key, email or company name is incorrect"), so
nobody can find out which keys, emails or companies exist (enumeration). The real reason goes
to the security log.

GET    /worker-keys                 list            (admin; RLS: members see nothing)
POST   /worker-keys                 create          (admin) -> the key, shown once
POST   /worker-keys/{id}/reissue    new key, same person (admin)
DELETE /worker-keys/{id}            revoke          (admin)
POST   /worker-keys/check           pre-check       (public, rate-limited per IP and per key prefix)
POST   /worker-keys/preview         invite link     (public, rate-limited per IP and per key prefix)
"""

import hashlib
import re
import secrets
import unicodedata
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, service_connection, user_connection
from core.ratelimit import RateLimiter, configured_limits, enforce, get_rate_limiter, limit, limit_by_ip
from core.security.events import record_security_event

router = APIRouter(prefix="/worker-keys", tags=["worker-keys"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]
AppSettings = Annotated[Settings, Depends(get_settings)]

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

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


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


class KeyCreated(BaseModel):
    key: KeyOut
    secret: str  # the key itself; shown ONCE (we only keep the hash)
    url: str  # invite link with the key in it (pre-fills the worker form)


class CheckBody(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    email: str = Field(min_length=3, max_length=254)
    company_name: str = Field(min_length=1, max_length=200)


class PreviewBody(BaseModel):
    key: str = Field(min_length=1, max_length=40)


class Preview(BaseModel):
    organization_name: str


KEY_SELECT = """
    select k.id, k.full_name, k.email, k.role, k.team_ids, k.created_at, k.expires_at,
           k.revoked_at, k.used_at,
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


async def _insert_key(conn: DbConnection, body: KeyCreate, settings: Settings) -> KeyCreated:
    """One new key for one person. Any older open key for the same email is revoked first, so
    each person has at most one key that works."""
    secret = new_key()
    await conn.execute(
        "update public.worker_keys set revoked_at = now() "
        "where email = %s and revoked_at is null and used_at is null",
        (body.email,),
    )
    # The insert policy checks: I am an admin, and every team is in my organization.
    cur = await conn.execute(
        """
        insert into public.worker_keys (org_id, key_hash, full_name, email, role, team_ids, created_by, expires_at)
        values (public.current_org_id(), %s, %s, %s, %s, %s, auth.uid(), now() + %s)
        returning id
        """,
        (key_hash(secret), body.full_name, body.email, body.role, sorted(set(body.team_ids), key=str),
         timedelta(days=min(settings.worker_key_ttl_days, 7))),
    )
    row = await cur.fetchone()
    assert row is not None
    cur = await conn.execute(KEY_SELECT + " where k.id = %s", (row["id"],))
    created = await cur.fetchone()
    assert created is not None
    return KeyCreated(key=KeyOut(**created), secret=secret, url=f"{settings.app_url.rstrip('/')}/invite/{secret}")


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit("worker_key_create_hour"))])
async def create_key(body: KeyCreate, user: User, pool: Pool, settings: AppSettings) -> KeyCreated:
    try:
        async with user_connection(pool, user.claims) as conn:
            return await _insert_key(conn, body, settings)
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.post(
    "/{key_id}/reissue", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit("worker_key_create_hour"))]
)
async def reissue_key(key_id: UUID, user: User, pool: Pool, settings: AppSettings) -> KeyCreated:
    """A new key for the same person (lost key, expired, revoked by mistake). Teams that were
    deleted meanwhile are dropped; if none is left, General."""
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
            return await _insert_key(conn, KeyCreate(**old), settings)
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(key_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "update public.worker_keys set revoked_at = now() "
            "where id = %s and revoked_at is null and used_at is null returning id",
            (key_id,),
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Key not found or no longer open.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- public endpoints (no login) -------------------------------------------------------------


async def _limit_prefix(request: Request, limiter: RateLimiter, settings: Settings, typed_key: str) -> None:
    """Second limit, per key prefix: many IPs guessing keys that start the same way."""
    prefix_key = "prefix:" + hashlib.sha256(key_prefix(typed_key).encode()).hexdigest()[:16]
    await enforce(limiter, [configured_limits(settings)["worker_key_prefix_hour"]], prefix_key,
                  pool=getattr(request.app.state, "db_pool", None))


@router.post(
    "/check", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(limit_by_ip("worker_key_check_minute"))]
)
async def check_key(
    body: CheckBody, request: Request, pool: Pool, limiter: Limiter, settings: AppSettings
) -> Response:
    """The worker form calls this before creating the account. 204 = go ahead; anything wrong =
    400 with the ONE generic message. The sign-up trigger checks everything again."""
    await _limit_prefix(request, limiter, settings, body.key)
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select reason, org_id from public.worker_key_check(%s, %s, %s)",
            (body.key, body.email, body.company_name),
        )
        row = await cur.fetchone()
    assert row is not None
    if row["reason"] != "ok":
        # The reason and the email (masked by the event writer) are for the admin's / operator's
        # log only. When the key exists, the event goes to that organization's admins.
        await record_security_event(
            pool, "worker_key_failed", org_id=row["org_id"], severity="warning",
            details={"reason": row["reason"], "email": body.email, "step": "check"},
        )
        raise HTTPException(status.HTTP_400_BAD_REQUEST, INVALID)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/preview", dependencies=[Depends(limit_by_ip("worker_key_lookup_minute"))])
async def preview_key(
    body: PreviewBody, request: Request, pool: Pool, limiter: Limiter, settings: AppSettings
) -> Preview:
    """/invite/<key> pre-fills the company name. Only for a key that still works; otherwise
    the same generic error."""
    await _limit_prefix(request, limiter, settings, body.key)
    async with service_connection(pool) as conn:
        cur = await conn.execute("select organization_name from public.worker_key_preview(%s)", (body.key,))
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, INVALID)
    return Preview(organization_name=row["organization_name"])
