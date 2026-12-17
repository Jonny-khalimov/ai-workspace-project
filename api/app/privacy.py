"""Privacy (Korea PIPA basics): delete my data, delete my organization, retention, audit log.

DELETE /me                  delete my account and my personal data (confirm: "삭제")
DELETE /organization        admin: delete the whole organization (confirm: the company name)
POST   /admin/retention/run admin: delete conversations older than CONVERSATION_RETENTION_DAYS
                            and llm_calls rows older than LLM_CALLS_RETENTION_DAYS (default 90)
                            and activity events older than ACTIVITY_RETENTION_DAYS (default 90)
GET    /admin/security-events  admin: the organization's security events

What "my data" is:
  conversations + messages (incl. feedback), agent runs + actions + reports, the agent's
  checkpoints (they hold the run's messages), cached answers to MY questions, my profile and my
  login. Team documents belong to the team: they stay, and the uploader becomes "deleted user"
  (documents.uploaded_by is set to null by the foreign key).

Why the backend role (service_connection) does the deleting: users can't delete their own login
(auth.users) or other people's rows through RLS. Every query below is limited to the VERIFIED
user id / organization id from the token, and the checks (confirmation text, admin, last admin)
run first.
"""

import logging
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.activity import record_activity
from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from apps.meetings.retention import purge_expired_audio
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, service_connection, user_connection
from core.ratelimit import limit
from core.security.events import record_security_event
from core.storage import StorageClient, StorageError, get_meeting_storage, get_storage

logger = logging.getLogger(__name__)
router = APIRouter(tags=["privacy"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Storage = Annotated[StorageClient, Depends(get_storage)]
MeetingStorage = Annotated[StorageClient, Depends(get_meeting_storage)]

DELETE_ACCOUNT_WORD = "삭제"
STORAGE_BATCH = 500


class DeleteMeRequest(BaseModel):
    confirm: str = Field(max_length=20)


class DeleteOrganizationRequest(BaseModel):
    confirm_name: str = Field(max_length=200)


class RetentionResult(BaseModel):
    deleted_conversations: int
    days: int | None  # None = conversation retention is off
    deleted_llm_calls: int = 0
    llm_calls_days: int | None = None
    deleted_activity: int = 0
    activity_days: int | None = None
    deleted_recordings: int = 0  # meeting audio past its date; transcripts and minutes stay
    deleted_applicants: int = 0  # of openings that were closed longer than HIRING_RETENTION_DAYS ago


class SecurityEventOut(BaseModel):
    id: UUID
    created_at: Any
    type: str
    severity: str
    user_id: UUID | None
    request_id: str | None
    details: dict[str, Any]


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"code": code, "message": message})


async def _me(pool: DbPool, user: CurrentUser) -> dict[str, Any]:
    """My profile + organization, read AS ME (RLS)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select p.org_id, p.role, o.name as org_name,
                   (select count(*) from public.profiles x where x.org_id = p.org_id and x.id <> p.id) as others,
                   (select count(*) from public.profiles x where x.org_id = p.org_id and x.role = 'admin') as admins
            from public.profiles p join public.organizations o on o.id = p.org_id
            where p.id = auth.uid()
            """
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profile not found.")
    return dict(row)


async def _delete_checkpoints(conn: DbConnection, run_ids: list[UUID]) -> None:
    """LangGraph checkpoints hold the agent's messages: they go with the runs."""
    if not run_ids:
        return
    threads = [str(r) for r in run_ids]
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        await conn.execute(f"delete from agent_checkpoints.{table} where thread_id = any(%s)", (threads,))


async def _remove_files(storage: StorageClient, user: CurrentUser, paths: list[str]) -> None:
    for i in range(0, len(paths), STORAGE_BATCH):
        await storage.remove(paths[i : i + STORAGE_BATCH], access_token=user.access_token)


async def _delete_private_files(pool: DbPool, user: CurrentUser, storage: StorageClient, meetings: StorageClient) -> None:
    """Files that only I can see: private documents and private recordings. Their rows are deleted with
    my profile (ON DELETE CASCADE), so the files have to go first or nobody could ever find them."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select file_path, parsed_path from public.documents where owner_id = auth.uid()")
        files = [p for r in await cur.fetchall() for p in (r["file_path"], r["parsed_path"]) if p]
        cur = await conn.execute(
            "select audio_path from public.meetings where owner_id = auth.uid() and audio_path is not null")
        recordings = [r["audio_path"] for r in await cur.fetchall()]
    await _remove_files(storage, user, files)
    await _remove_files(meetings, user, recordings)


async def _delete_org_files(
    pool: DbPool, user: CurrentUser, storage: StorageClient, meetings: StorageClient, org_id: UUID
) -> int:
    """Remove every stored file of the organization, using the ADMIN's own token (Storage RLS).

    Storage only lets team members touch a team's files, and an admin is not always in every
    team, so the admin first joins all teams (allowed for admins by RLS). The organization is
    deleted right after, so these memberships do not outlive the request."""
    async with user_connection(pool, user.claims) as conn:
        await conn.execute(
            "insert into public.team_members (team_id, user_id) "
            "select id, auth.uid() from public.teams where org_id = %s on conflict do nothing",
            (org_id,),
        )
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select file_path, parsed_path from public.documents where org_id = %s", (org_id,)
        )
        paths = [p for r in await cur.fetchall() for p in (r["file_path"], r["parsed_path"]) if p]
        cur = await conn.execute(
            "select audio_path from public.meetings where org_id = %s and audio_path is not null", (org_id,)
        )
        recordings = [r["audio_path"] for r in await cur.fetchall()]
    await _remove_files(storage, user, paths)
    await _remove_files(meetings, user, recordings)
    return len(paths) + len(recordings)


async def _delete_organization(pool: DbPool, org_id: UUID) -> dict[str, int]:
    """Database part: the organization row cascades to teams, memberships, documents, chunks,
    conversations, messages, employee keys, profiles, agent data, caches and its security events.
    Then the members' logins are deleted (an account without a profile can't do anything)."""
    async with service_connection(pool) as conn:
        cur = await conn.execute("select id from public.profiles where org_id = %s", (org_id,))
        members = [r["id"] for r in await cur.fetchall()]
        cur = await conn.execute("select id from public.agent_runs where org_id = %s", (org_id,))
        await _delete_checkpoints(conn, [r["id"] for r in await cur.fetchall()])
        cur = await conn.execute("select count(*) as n from public.documents where org_id = %s", (org_id,))
        row = await cur.fetchone()
        documents = int(row["n"]) if row else 0
        await conn.execute("delete from public.organizations where id = %s", (org_id,))
        if members:
            await conn.execute("delete from auth.users where id = any(%s)", (members,))
    return {"members": len(members), "documents": documents}


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(limit("privacy_hour"))])
async def delete_me(
    body: DeleteMeRequest, user: User, pool: Pool, storage: Storage, meetings: MeetingStorage
) -> Response:
    if body.confirm.strip() != DELETE_ACCOUNT_WORD:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            {"code": "confirm_mismatch", "message": f'Type "{DELETE_ACCOUNT_WORD}" to confirm.'})
    me = await _me(pool, user)
    if me["others"] and me["role"] == "admin" and me["admins"] <= 1:
        raise _conflict(
            "last_admin",
            "You are the only admin of an organization with other members. Make someone else an admin first, "
            "or delete the organization.",
        )

    if not me["others"]:
        # Alone in the organization: deleting the account means deleting the organization too.
        try:
            await _delete_org_files(pool, user, storage, meetings, me["org_id"])
        except StorageError as exc:
            logger.error("delete_me_storage_failed status=%s", exc.status_code)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not delete the stored files. Please try again.") from exc
        counts = await _delete_organization(pool, me["org_id"])
        await record_security_event(pool, "account_deleted", severity="info",
                                    details={"organization_deleted": True, **counts})
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    try:
        await _delete_private_files(pool, user, storage, meetings)
    except StorageError as exc:
        logger.error("delete_me_storage_failed status=%s", exc.status_code)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not delete the stored files. Please try again.") from exc
    async with service_connection(pool) as conn:
        cur = await conn.execute("select id from public.agent_runs where user_id = %s", (user.user_id,))
        await _delete_checkpoints(conn, [r["id"] for r in await cur.fetchall()])
        cur = await conn.execute("delete from public.conversations where user_id = %s", (user.user_id,))
        conversations = cur.rowcount
        await conn.execute("delete from public.agent_reports where user_id = %s", (user.user_id,))
        await conn.execute("delete from public.answer_cache where created_by = %s", (user.user_id,))
        # Cascades: team memberships, remaining agent rows. Sets uploaded_by / key authors to null.
        await conn.execute("delete from public.profiles where id = %s", (user.user_id,))
        await conn.execute("delete from auth.users where id = %s", (user.user_id,))
    await record_security_event(pool, "account_deleted", org_id=me["org_id"], severity="info",
                                details={"conversations": conversations})
    # Only a masked address: the admins learn that someone left, the personal data is gone.
    await record_activity(pool, "member_deleted_profile", me["org_id"], email=user.email)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/organization", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(limit("privacy_hour"))])
async def delete_organization(
    body: DeleteOrganizationRequest, user: User, pool: Pool, storage: Storage, meetings: MeetingStorage
) -> Response:
    me = await _me(pool, user)
    if me["role"] != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "not_admin", "message": "Only admins can do this."})
    if body.confirm_name.strip() != me["org_name"].strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            {"code": "confirm_mismatch", "message": "Type the company name exactly to confirm."})
    try:
        files = await _delete_org_files(pool, user, storage, meetings, me["org_id"])
    except StorageError as exc:
        logger.error("delete_org_storage_failed status=%s", exc.status_code)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not delete the stored files. Please try again.") from exc
    counts = await _delete_organization(pool, me["org_id"])
    # The organization's own events are gone with it; this one has no org id, so it stays.
    await record_security_event(pool, "organization_deleted", severity="info", details={"files": files, **counts})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/admin/retention/run", dependencies=[Depends(limit("privacy_hour"))])
async def run_retention(
    user: User, pool: Pool, meetings: MeetingStorage, settings: Annotated[Settings, Depends(get_settings)]
) -> RetentionResult:
    days = settings.conversation_retention_days
    usage_days = settings.llm_calls_retention_days
    activity_days = settings.activity_retention_days
    if not days and not usage_days and not activity_days:
        raise _conflict("retention_off", "Retention is off (CONVERSATION_RETENTION_DAYS is not set).")
    deleted = deleted_calls = deleted_activity = 0
    try:
        async with user_connection(pool, user.claims) as conn:
            if days:
                cur = await conn.execute("select public.purge_old_conversations(%s) as n", (days,))
                row = await cur.fetchone()
                deleted = int(row["n"]) if row else 0
            if usage_days:  # Step 13: usage rows (no text in them, but no reason to keep them forever)
                cur = await conn.execute("select public.purge_old_llm_calls(%s) as n", (usage_days,))
                row = await cur.fetchone()
                deleted_calls = int(row["n"]) if row else 0
            if activity_days:
                cur = await conn.execute("select public.purge_old_activity(%s) as n", (activity_days,))
                row = await cur.fetchone()
                deleted_activity = int(row["n"]) if row else 0
    except psycopg.Error as exc:
        raise_db_error(exc)
    recordings = await purge_expired_audio(pool, meetings, user)  # admins only get here: the functions above check
    me = await _me(pool, user)
    async with service_connection(pool) as conn:
        cur = await conn.execute("select public.purge_expired_applicants(%s, %s) as n", (settings.hiring_retention_days, me["org_id"]))
        row = await cur.fetchone()
        applicants = int(row["n"]) if row else 0
    async with service_connection(pool) as conn:  # checkpoints of runs that no longer exist
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            await conn.execute(
                f"delete from agent_checkpoints.{table} t where not exists "
                f"(select 1 from public.agent_runs r where r.id::text = t.thread_id)"
            )
    await record_security_event(pool, "retention_purge", user_id=user.user_id, severity="info",
                                details={"days": days, "deleted_conversations": deleted,
                                         "llm_calls_days": usage_days, "deleted_llm_calls": deleted_calls,
                                         "activity_days": activity_days, "deleted_activity": deleted_activity,
                                         "deleted_recordings": recordings, "deleted_applicants": applicants})
    return RetentionResult(deleted_conversations=deleted, days=days or None,
                           deleted_llm_calls=deleted_calls, llm_calls_days=usage_days or None,
                           deleted_activity=deleted_activity, activity_days=activity_days or None,
                           deleted_recordings=recordings, deleted_applicants=applicants)


@router.get("/admin/security-events")
async def security_events(
    user: User, pool: Pool, limit_: Annotated[int, Query(alias="limit", ge=1, le=200)] = 50
) -> list[SecurityEventOut]:
    """RLS: admins see their organization's events; everyone else gets an empty list."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select id, created_at, type, severity, user_id, request_id, details from public.security_events "
            "order by created_at desc limit %s",
            (limit_,),
        )
        return [SecurityEventOut(**r) for r in await cur.fetchall()]
