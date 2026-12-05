"""GET /me: who am I, which company, which teams."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, user_connection

router = APIRouter()


class Organization(BaseModel):
    id: UUID
    name: str


class Team(BaseModel):
    id: UUID
    name: str


class MeResponse(BaseModel):
    user_id: UUID
    email: str | None
    full_name: str | None
    role: Literal["admin", "member"]
    organization: Organization
    teams: list[Team]


@router.get("/me")
async def read_me(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    pool: Annotated[DbPool, Depends(get_pool)],
) -> MeResponse:
    # Runs as the user, so RLS decides what is visible. No manual
    # "where org_id = ..." filters are needed for security.
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select p.full_name, p.role, o.id as org_id, o.name as org_name
            from public.profiles p
            join public.organizations o on o.id = p.org_id
            where p.id = auth.uid()
            """
        )
        profile = await cur.fetchone()
        if profile is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")

        cur = await conn.execute(
            """
            select t.id, t.name
            from public.teams t
            join public.team_members tm on tm.team_id = t.id
            where tm.user_id = auth.uid()
            order by t.name
            """
        )
        teams = await cur.fetchall()

    return MeResponse(
        user_id=user.user_id,
        email=user.email,
        full_name=profile["full_name"],
        role=profile["role"],
        organization=Organization(id=profile["org_id"], name=profile["org_name"]),
        teams=[Team(id=t["id"], name=t["name"]) for t in teams],
    )
