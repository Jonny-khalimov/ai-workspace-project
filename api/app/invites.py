"""The company invite link: /signup?type=employee&org=<public id>.

The id is PUBLIC: all it does is open the employee form with the company name filled in. Joining
still needs the secret key, which is never in a URL. It is random (not the organization's UUID, not
its name), one per organization, and an admin can replace it, which stops the old links.

GET  /invite-link              the link              (admin)
POST /invite-link/regenerate   a new link            (admin)
GET  /invite-link/{public_id}  the company's name    (public, rate-limited per IP)
"""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.teams import require_admin
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, service_connection, user_connection
from core.ratelimit import limit_by_ip

router = APIRouter(prefix="/invite-link", tags=["invite-link"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
AppSettings = Annotated[Settings, Depends(get_settings)]

INVITE_ID = re.compile(r"^[0-9a-f]{20}$")


class InviteLink(BaseModel):
    url: str


class InvitedCompany(BaseModel):
    company_name: str


def invite_url(settings: Settings, invite_id: str) -> str:
    return f"{settings.app_url.rstrip('/')}/signup?type=employee&org={invite_id}"


@router.get("")
async def read_link(user: User, pool: Pool, settings: AppSettings) -> InviteLink:
    async with user_connection(pool, user.claims) as conn:
        await require_admin(conn)
        cur = await conn.execute("select invite_id from public.organizations where id = public.current_org_id()")
        row = await cur.fetchone()
    assert row is not None
    return InviteLink(url=invite_url(settings, row["invite_id"]))


@router.post("/regenerate")
async def regenerate_link(user: User, pool: Pool, settings: AppSettings) -> InviteLink:
    async with user_connection(pool, user.claims) as conn:
        await require_admin(conn)
        cur = await conn.execute(
            "update public.organizations set invite_id = default where id = public.current_org_id() returning invite_id")
        row = await cur.fetchone()
    assert row is not None
    return InviteLink(url=invite_url(settings, row["invite_id"]))


@router.get("/{public_id}", dependencies=[Depends(limit_by_ip("invite_lookup_minute"))])
async def invited_company(public_id: str, pool: Pool) -> InvitedCompany:
    row = None
    if INVITE_ID.match(public_id):
        async with service_connection(pool) as conn:
            cur = await conn.execute("select name from public.organizations where invite_id = %s", (public_id,))
            row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            {"code": "invite_not_found", "message": "This invite link no longer works."})
    return InvitedCompany(company_name=row["name"])
