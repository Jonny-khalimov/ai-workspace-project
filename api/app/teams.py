"""Team and member management (admin screens).

The database enforces every rule (RLS: only admins of the organization may change teams or
memberships; trigger: "General" and the last team are protected; set_member_role(): at
least one admin stays). This module only adds a friendly 403 up front and clear messages.

GET    /teams                          teams of my organization + member counts
POST   /teams                          create            (admin)
PATCH  /teams/{id}                     rename            (admin)
DELETE /teams/{id}                     delete            (admin)
PUT    /teams/{id}/members/{user_id}   add a member      (admin)
DELETE /teams/{id}/members/{user_id}   remove a member   (admin)
GET    /members                        everyone in my organization (admin)
PATCH  /members/{user_id}/role         admin / member    (admin)
PATCH  /members/{user_id}/hiring       hiring permission (admin)
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator

from app.db_errors import raise_db_error
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, user_connection

router = APIRouter(tags=["teams"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]


class TeamOut(BaseModel):
    id: UUID
    name: str
    member_count: int
    is_member: bool  # am I in this team?
    created_at: datetime


class TeamName(BaseModel):
    name: str = Field(min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def tidy(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name:
            raise ValueError("The name is empty.")
        return name


class MemberOut(BaseModel):
    user_id: UUID
    full_name: str | None
    email: str | None
    role: Literal["admin", "member"]
    team_ids: list[UUID]
    created_at: datetime
    can_hire: bool = False  # the permission itself; admins may hire without it


class HiringPermission(BaseModel):
    allowed: bool


class RoleChange(BaseModel):
    role: Literal["admin", "member"]


async def require_admin(conn: DbConnection) -> None:
    """A clear 403 before trying. The database would refuse anyway (RLS / functions)."""
    cur = await conn.execute("select public.is_org_admin() as admin")
    row = await cur.fetchone()
    if not row or not row["admin"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "not_admin", "message": "Only admins can do this."})


async def _team(conn: DbConnection, team_id: UUID) -> TeamOut:
    cur = await conn.execute(
        """
        select t.id, t.name, t.created_at,
               (select count(*) from public.team_members tm where tm.team_id = t.id) as member_count,
               exists (select 1 from public.team_members tm where tm.team_id = t.id and tm.user_id = auth.uid())
                 as is_member
        from public.teams t where t.id = %s
        """,
        (team_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team not found.")
    return TeamOut(**row)


@router.get("/teams")
async def list_teams(user: User, pool: Pool) -> list[TeamOut]:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select t.id, t.name, t.created_at,
                   count(tm.user_id) as member_count,
                   coalesce(bool_or(tm.user_id = auth.uid()), false) as is_member
            from public.teams t
            left join public.team_members tm on tm.team_id = t.id
            group by t.id
            order by (t.name = 'General') desc, t.name
            """
        )
        return [TeamOut(**r) for r in await cur.fetchall()]


@router.post("/teams", status_code=status.HTTP_201_CREATED)
async def create_team(body: TeamName, user: User, pool: Pool) -> TeamOut:
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            cur = await conn.execute(
                "insert into public.teams (org_id, name) values (public.current_org_id(), %s) returning id",
                (body.name,),
            )
            row = await cur.fetchone()
            assert row is not None
            return await _team(conn, row["id"])
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.patch("/teams/{team_id}")
async def rename_team(team_id: UUID, body: TeamName, user: User, pool: Pool) -> TeamOut:
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            cur = await conn.execute("update public.teams set name = %s where id = %s returning id", (body.name, team_id))
            if await cur.fetchone() is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Team not found.")
            return await _team(conn, team_id)
    except psycopg.Error as exc:
        raise_db_error(exc)


@router.delete("/teams/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(team_id: UUID, user: User, pool: Pool) -> Response:
    """Only an empty team (no documents) can be deleted; the database refuses otherwise."""
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            cur = await conn.execute("delete from public.teams where id = %s returning id", (team_id,))
            if await cur.fetchone() is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Team not found.")
    except psycopg.Error as exc:
        raise_db_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/teams/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def add_member(team_id: UUID, user_id: UUID, user: User, pool: Pool) -> Response:
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            # The RLS policy checks that BOTH the team and the person are in my organization.
            await conn.execute(
                "insert into public.team_members (team_id, user_id) values (%s, %s) on conflict do nothing",
                (team_id, user_id),
            )
    except psycopg.Error as exc:
        if isinstance(exc, psycopg.errors.ForeignKeyViolation | psycopg.errors.InsufficientPrivilege):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Team or member not found.") from exc
        raise_db_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/teams/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(team_id: UUID, user_id: UUID, user: User, pool: Pool) -> Response:
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            cur = await conn.execute(
                "delete from public.team_members where team_id = %s and user_id = %s returning team_id",
                (team_id, user_id),
            )
            if await cur.fetchone() is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Membership not found.")
    except psycopg.Error as exc:
        raise_db_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/members")
async def list_members(user: User, pool: Pool) -> list[MemberOut]:
    async with user_connection(pool, user.claims) as conn:
        await require_admin(conn)
        cur = await conn.execute("select * from public.org_members()")
        return [MemberOut(**r) for r in await cur.fetchall()]


@router.patch("/members/{user_id}/role", status_code=status.HTTP_204_NO_CONTENT)
async def change_role(user_id: UUID, body: RoleChange, user: User, pool: Pool) -> Response:
    try:
        async with user_connection(pool, user.claims) as conn:
            await conn.execute("select public.set_member_role(%s, %s)", (user_id, body.role))
    except psycopg.Error as exc:
        raise_db_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/members/{user_id}/hiring", status_code=status.HTTP_204_NO_CONTENT)
async def change_hiring_permission(user_id: UUID, body: HiringPermission, user: User, pool: Pool) -> Response:
    try:
        async with user_connection(pool, user.claims) as conn:
            await conn.execute("select public.set_hiring_permission(%s, %s)", (user_id, body.allowed))
    except psycopg.Error as exc:
        raise_db_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
