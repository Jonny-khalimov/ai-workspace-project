"""Invite links (no email sending).

An admin creates a link -> we make a random token, store ONLY its SHA-256 hash, and show
the link once. Whoever opens it:
  * logged out -> sees a preview (company, teams) -> signs up with the token in the signup
    metadata -> the signup trigger puts them into the inviter's organization (no new one);
  * logged in  -> POST /invites/accept -> accept_invite() adds them.
Single use, expires after 7 days, revocable. All checks happen inside the database.

GET    /invites          list           (admin)
POST   /invites          create         (admin) -> the link, shown once
DELETE /invites/{id}     revoke         (admin)
POST   /invites/lookup   preview        (public, rate-limited per IP)
POST   /invites/accept   join           (logged in)
"""

import hashlib
import math
import secrets
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, anon_connection, get_pool, user_connection
from core.ratelimit import SlidingWindowLimiter

router = APIRouter(prefix="/invites", tags=["invites"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]

type InviteStatus = Literal["valid", "expired", "revoked", "used"]


def new_token() -> str:
    """32 random bytes (256 bits), URL-safe: impossible to guess."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """Must equal public.invite_token_hash() in the database."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class InviteCreate(BaseModel):
    role: Literal["admin", "member"] = "member"
    team_ids: list[UUID] = Field(min_length=1, max_length=50)


class InviteOut(BaseModel):
    id: UUID
    role: Literal["admin", "member"]
    team_ids: list[UUID]
    team_names: list[str]
    created_by_name: str | None
    accepted_by_name: str | None
    created_at: datetime
    expires_at: datetime
    status: InviteStatus


class InviteCreated(BaseModel):
    invite: InviteOut
    url: str  # contains the token; shown ONCE (we only keep the hash)


class TokenBody(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class InvitePreview(BaseModel):
    organization_name: str
    role: Literal["admin", "member"]
    team_names: list[str]
    expires_at: datetime
    status: InviteStatus


class Accepted(BaseModel):
    organization_id: UUID


INVITE_SELECT = """
    select i.id, i.role, i.team_ids, i.created_at, i.expires_at,
           array(select t.name from public.teams t where t.id = any(i.team_ids) order by t.name) as team_names,
           c.full_name as created_by_name, a.full_name as accepted_by_name,
           case when i.revoked_at is not null then 'revoked'
                when i.accepted_at is not null then 'used'
                when i.expires_at <= now() then 'expired'
                else 'valid' end as status
    from public.invites i
    left join public.profiles c on c.id = i.created_by
    left join public.profiles a on a.id = i.accepted_by
"""


@lru_cache
def get_lookup_limiter() -> SlidingWindowLimiter:
    return SlidingWindowLimiter(get_settings().invite_lookup_rate_limit_per_minute, window_s=60.0)


def lookup_rate_limit(request: Request, limiter: Annotated[SlidingWindowLimiter, Depends(get_lookup_limiter)]) -> None:
    retry_after = limiter.check(request.client.host if request.client else "unknown")
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests.", headers={"Retry-After": str(math.ceil(retry_after))}
        )


@router.get("")
async def list_invites(user: User, pool: Pool) -> list[InviteOut]:
    """RLS: only admins see invites (a member gets an empty list)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(INVITE_SELECT + " order by i.created_at desc limit 100")
        return [InviteOut(**r) for r in await cur.fetchall()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_invite(
    body: InviteCreate, user: User, pool: Pool, settings: Annotated[Settings, Depends(get_settings)]
) -> InviteCreated:
    token = new_token()
    try:
        async with user_connection(pool, user.claims) as conn:
            # The insert policy checks: I am an admin, and every team is in my organization.
            cur = await conn.execute(
                """
                insert into public.invites (org_id, token_hash, role, team_ids, created_by, expires_at)
                values (public.current_org_id(), %s, %s, %s, auth.uid(), now() + %s)
                returning id
                """,
                (token_hash(token), body.role, sorted(set(body.team_ids), key=str),
                 timedelta(days=min(settings.invite_ttl_days, 7))),
            )
            row = await cur.fetchone()
            assert row is not None
            cur = await conn.execute(INVITE_SELECT + " where i.id = %s", (row["id"],))
            invite = await cur.fetchone()
    except psycopg.Error as exc:
        raise_db_error(exc)
    assert invite is not None
    return InviteCreated(invite=InviteOut(**invite), url=f"{settings.app_url.rstrip('/')}/invite/{token}")


@router.delete("/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(invite_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "update public.invites set revoked_at = now() "
            "where id = %s and revoked_at is null and accepted_at is null returning id",
            (invite_id,),
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Invite not found or no longer open.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/lookup", dependencies=[Depends(lookup_rate_limit)])
async def lookup_invite(body: TokenBody, pool: Pool) -> InvitePreview:
    """Public: the invite page shows who invited you BEFORE you sign up. The token is the
    permission; we run as `anon`, which may only call invite_preview()."""
    async with anon_connection(pool) as conn:
        cur = await conn.execute("select * from public.invite_preview(%s)", (body.token,))
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "invite_invalid", "message": "This invite link is not valid."})
    return InvitePreview(**row)


@router.post("/accept")
async def accept_invite(body: TokenBody, user: User, pool: Pool) -> Accepted:
    try:
        async with user_connection(pool, user.claims) as conn:
            cur = await conn.execute("select public.accept_invite(%s) as org_id", (body.token,))
            row = await cur.fetchone()
    except psycopg.Error as exc:
        raise_db_error(exc)
    assert row is not None
    return Accepted(organization_id=row["org_id"])
