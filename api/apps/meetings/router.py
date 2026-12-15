"""Meeting assistant API (login required). Every query runs AS THE USER, so RLS decides what exists.

Upload, in three steps (the file never passes through this API, see StorageClient):
  POST /meetings                 the row (with the consent) + a signed upload URL for exactly one path
  PUT  <that URL>                the browser sends the file straight to Supabase Storage
  POST /meetings/{id}/uploaded   checks the real file type, then queues the background job

Afterwards:
  GET    /meetings, /meetings/config, /meetings/{id}, /meetings/{id}/audio-url, /meetings/{id}/docx
  DELETE /meetings/{id}                     creator or admin
  POST   /meetings/{id}/retry               after a failure: goes on with the step that failed
  POST   /meetings/{id}/speakers            rename, merge, or link to a member
  GET/PUT /meetings/{id}/minutes            an older version / save a new one
  POST, PATCH, DELETE /meetings/{id}/actions
  POST   /meetings/{id}/email, /calendar    prepare an action; it runs after the user approves it
"""

import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb

from app.config import Settings, get_settings
from apps.documents.agent import get_agent_service
from apps.documents.files import storage_folder
from apps.meetings.dates import SEOUL, seoul_today
from apps.meetings.export import minutes_docx, minutes_email
from apps.meetings.minutes import Minutes
from apps.meetings.retention import purge_expired_audio
from apps.meetings.schemas import (
    ActionItemFields,
    ActionItemOut,
    ActionItemPatch,
    AudioUrlOut,
    MeetingCreate,
    MeetingCreated,
    MeetingDetail,
    MeetingOut,
    MeetingSettings,
    MinutesOut,
    MinutesSave,
    MinutesVersion,
    PreparedAction,
    SegmentOut,
    SpeakerChange,
    UploadTarget,
)
from apps.meetings.store import add_minutes, latest_minutes, load_actions, load_content
from apps.meetings.worker import MeetingWorker
from core.agents.service import ActionRefusedError, AgentService
from core.audio.detect import HEAD_BYTES, detect_audio
from core.audio.models import AUDIO_FORMATS, AUDIO_MIME_TYPES
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, service_connection, user_connection
from core.ratelimit import limit
from core.storage import StorageClient, StorageError, StorageNotFoundError, get_meeting_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/meetings", tags=["meetings"])


def get_worker(request: Request) -> MeetingWorker:
    worker: MeetingWorker = request.app.state.meeting_worker
    return worker


User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Storage = Annotated[StorageClient, Depends(get_meeting_storage)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Worker = Annotated[MeetingWorker, Depends(get_worker)]
Agent = Annotated[AgentService, Depends(get_agent_service)]

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LIST_LIMIT = 200
REINDEX_DELAY_S = 5  # several quick edits become one index update

COLUMNS = """
    m.id, m.team_id, m.owner_id is not null as private, m.title, m.meeting_date, m.participants, m.duration_s,
    m.status, m.processing_stage, m.chunks_total, m.chunks_done, m.waiting_until, m.error_code, m.created_by,
    p.full_name as created_by_name, m.created_at,
    (m.created_by = auth.uid() or public.is_org_admin()) as can_delete
"""
FROM = "public.meetings m left join public.profiles p on p.id = m.created_by"


def _error(http_status: int, code: str, message: str) -> HTTPException:
    return HTTPException(http_status, {"code": code, "message": message})


def _not_found() -> HTTPException:  # missing or hidden by RLS: the same answer
    return _error(status.HTTP_404_NOT_FOUND, "meeting_not_found", "Meeting not found.")


async def _meeting(conn: DbConnection, meeting_id: UUID) -> MeetingOut:
    cur = await conn.execute(f"select {COLUMNS} from {FROM} where m.id = %s", (meeting_id,))
    row = await cur.fetchone()
    if row is None:
        raise _not_found()
    return MeetingOut.model_validate(row)


async def _ready(conn: DbConnection, meeting_id: UUID) -> MeetingOut:
    meeting = await _meeting(conn, meeting_id)
    if meeting.status != "ready":
        raise _error(status.HTTP_409_CONFLICT, "meeting_not_ready", "The meeting is not finished yet.")
    return meeting


async def _content(conn: DbConnection, meeting_id: UUID) -> Any:
    await _ready(conn, meeting_id)
    content = await load_content(conn, meeting_id)
    if content is None:
        raise _not_found()
    return content


async def _check_members(conn: DbConnection, ids: list[UUID]) -> None:
    """Only people of my own organization can be linked (RLS on profiles shows nobody else)."""
    if not ids:
        return
    cur = await conn.execute("select count(*) as n from public.profiles where id = any(%s)", (list(set(ids)),))
    row = await cur.fetchone()
    if row is None or row["n"] != len(set(ids)):
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_member", "This person is not in your organization.")


async def _reindex(pool: DbPool, worker: MeetingWorker, meeting_id: UUID) -> None:
    """After an edit: the same job runs its "index" step again, so chat sees the new text."""
    async with service_connection(pool) as conn:
        await conn.execute(
            "update public.meeting_jobs set step = 'index', attempts = 0, run_after = now() + make_interval(secs => %s) "
            "where meeting_id = %s and step in ('index', 'done')",
            (REINDEX_DELAY_S, meeting_id),
        )
    worker.wake_in(REINDEX_DELAY_S)


# --- list, create, upload ---------------------------------------------------------------------------


@router.get("/config")
async def meeting_settings(user: User, settings: AppSettings) -> MeetingSettings:
    return MeetingSettings(max_upload_mb=settings.meeting_max_upload_mb, max_minutes=settings.meeting_max_minutes,
                           retention_days=settings.meeting_audio_retention_days, formats=list(AUDIO_FORMATS))


@router.get("")
async def list_meetings(
    background: BackgroundTasks, user: User, pool: Pool, storage: Storage,
    team_id: Annotated[UUID | None, Query()] = None,
) -> list[MeetingOut]:
    """Newest first: the team's meetings (or all my teams') plus my private ones."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            f"select {COLUMNS} from {FROM} "
            "where m.owner_id is not null or %(team)s::uuid is null or m.team_id = %(team)s "
            "order by m.meeting_date desc, m.created_at desc limit %(limit)s",
            {"team": team_id, "limit": LIST_LIMIT},
        )
        meetings = [MeetingOut.model_validate(r) for r in await cur.fetchall()]
    background.add_task(purge_expired_audio, pool, storage, user)
    return meetings


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit("upload_hour"))])
async def create_meeting(body: MeetingCreate, user: User, pool: Pool, storage: Storage, settings: AppSettings
                         ) -> MeetingCreated:
    if not body.consent:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "consent_required",
                     "Confirm that all participants agreed to the recording and AI processing.")
    if body.audio_size > settings.meeting_max_upload_mb * 1024 * 1024:
        raise _error(status.HTTP_413_CONTENT_TOO_LARGE, "audio_too_big",
                     f"The file is too big (max {settings.meeting_max_upload_mb} MB).")
    meeting_id = uuid4()
    owner_id = user.user_id if body.private else None
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select t.org_id from public.teams t join public.team_members tm on tm.team_id = t.id "
            "where t.id = %s and tm.user_id = auth.uid()", (body.team_id,))
        team = await cur.fetchone()
        if team is None:
            raise _error(status.HTTP_403_FORBIDDEN, "not_team_member", "You are not a member of this team.")
        await _check_members(conn, [p.member_id for p in body.participants if p.member_id])
        path = f"{storage_folder(team['org_id'], body.team_id, meeting_id, owner_id)}/audio.{body.audio_format}"
        # The consent: who = this user, when = the column's default now(). Neither can be updated later.
        await conn.execute(
            """
            insert into public.meetings (id, org_id, team_id, owner_id, title, meeting_date, participants, audio_path,
                                         audio_format, audio_size, consent_confirmed_by, created_by)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, auth.uid(), auth.uid())
            """,
            (meeting_id, team["org_id"], body.team_id, owner_id, body.title, body.meeting_date,
             Jsonb([p.model_dump(mode="json") for p in body.participants]), path, body.audio_format, body.audio_size),
        )
        meeting = await _meeting(conn, meeting_id)
    try:
        url = await storage.create_signed_upload_url(path, access_token=user.access_token)
    except StorageError as exc:
        logger.error("meeting_upload_url_failed id=%s status=%s", meeting_id, exc.status_code)
        async with user_connection(pool, user.claims) as conn:
            await conn.execute("delete from public.meetings where id = %s", (meeting_id,))
        raise _error(status.HTTP_502_BAD_GATEWAY, "storage_failed", "Could not prepare the upload. Try again.") from exc
    return MeetingCreated(meeting=meeting, upload=UploadTarget(url=url, content_type=AUDIO_MIME_TYPES[body.audio_format]))


@router.post("/{meeting_id}/uploaded", status_code=status.HTTP_202_ACCEPTED)
async def upload_finished(
    meeting_id: UUID, user: User, pool: Pool, storage: Storage, settings: AppSettings, worker: Worker
) -> MeetingOut:
    async with user_connection(pool, user.claims) as conn:
        meeting = await _meeting(conn, meeting_id)
        cur = await conn.execute("select audio_path, audio_format from public.meetings where id = %s", (meeting_id,))
        file = await cur.fetchone()
    if meeting.created_by != user.user_id:
        raise _not_found()
    if meeting.status != "uploading" or file is None:
        raise _error(status.HTTP_409_CONFLICT, "already_uploaded", "This recording was already uploaded.")
    path = file["audio_path"]
    try:
        head, size = await storage.download_head(path, HEAD_BYTES, access_token=user.access_token)
    except StorageNotFoundError as exc:
        raise _error(status.HTTP_409_CONFLICT, "upload_missing", "The file has not arrived. Please upload it again.") from exc
    except StorageError as exc:
        raise _error(status.HTTP_502_BAD_GATEWAY, "storage_failed", "Could not read the uploaded file. Try again.") from exc

    # The content decides, not the name: a renamed file is removed again, together with its meeting.
    if detect_audio(head) != file["audio_format"]:
        await _delete(pool, storage, user, meeting_id, path)
        raise _error(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "audio_wrong_type",
                     f"The content of this file is not {file['audio_format'].upper()} audio.")
    audio_url = await _job_url(storage, user, path, settings)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "update public.meetings set status = 'processing', processing_stage = 'queued', audio_size = %s "
            "where id = %s and status = 'uploading' returning id", (size, meeting_id))
        if await cur.fetchone() is None:
            raise _error(status.HTTP_409_CONFLICT, "already_uploaded", "This recording was already uploaded.")
        cur = await conn.execute("select answer_language from public.profiles where id = auth.uid()")
        profile = await cur.fetchone()
    async with service_connection(pool) as conn:
        await conn.execute("update public.meetings set audio_delete_after = now() + make_interval(days => %s) where id = %s",
                           (settings.meeting_audio_retention_days, meeting_id))
        # "auto" means the language of the question; here that is the language of the meeting: Korean.
        await conn.execute(
            "insert into public.meeting_jobs (meeting_id, audio_url, answer_language) values (%s, %s, %s) "
            "on conflict (meeting_id) do nothing",
            (meeting_id, audio_url, "en" if profile and profile["answer_language"] == "en" else "ko"))
    worker.wake()
    async with user_connection(pool, user.claims) as conn:
        return await _meeting(conn, meeting_id)


async def _job_url(storage: StorageClient, user: CurrentUser, path: str, settings: Settings) -> str:
    """The job may run after the user's login has expired (hours of quota waiting, a restart). It reads
    the recording with this link; Storage checks the user's read rule when it makes the link."""
    try:
        return await storage.create_signed_url(path, expires_in_s=settings.meeting_job_url_days * 86400,
                                               access_token=user.access_token)
    except StorageNotFoundError as exc:
        raise _error(status.HTTP_410_GONE, "audio_missing", "The recording is no longer available.") from exc
    except StorageError as exc:
        raise _error(status.HTTP_502_BAD_GATEWAY, "storage_failed", "Could not read the recording. Try again.") from exc


@router.post("/{meeting_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_meeting(meeting_id: UUID, user: User, pool: Pool, storage: Storage, settings: AppSettings, worker: Worker
                        ) -> MeetingOut:
    """Goes on with the failed step; finished pieces of the transcription are not paid for twice."""
    async with user_connection(pool, user.claims) as conn:
        meeting = await _meeting(conn, meeting_id)
        cur = await conn.execute("select audio_path from public.meetings where id = %s", (meeting_id,))
        file = await cur.fetchone()
    if meeting.status != "failed":
        raise _error(status.HTTP_409_CONFLICT, "not_failed", "This meeting has not failed.")
    if file is None or not file["audio_path"]:
        raise _error(status.HTTP_410_GONE, "audio_missing", "The recording is no longer available.")
    audio_url = await _job_url(storage, user, file["audio_path"], settings)
    async with user_connection(pool, user.claims) as conn:
        await conn.execute("update public.meetings set status = 'processing', processing_stage = 'queued', "
                           "error_code = null, waiting_until = null where id = %s and status = 'failed'", (meeting_id,))
    async with service_connection(pool) as conn:
        await conn.execute("update public.meeting_jobs set audio_url = %s, attempts = 0, run_after = now(), "
                           "claimed_at = null where meeting_id = %s", (audio_url, meeting_id))
    worker.wake()
    async with user_connection(pool, user.claims) as conn:
        return await _meeting(conn, meeting_id)


# --- one meeting -------------------------------------------------------------------------------------


def _version(row: dict[str, Any]) -> dict[str, Any]:
    return {"version": row["version"], "created_at": row["created_at"], "created_by_name": row["created_by_name"],
            "by_ai": row["created_by"] is None}


@router.get("/{meeting_id}")
async def get_meeting(meeting_id: UUID, user: User, pool: Pool) -> MeetingDetail:
    async with user_connection(pool, user.claims) as conn:
        meeting = await _meeting(conn, meeting_id)
        cur = await conn.execute(
            """
            select c.full_name as consent_confirmed_by_name, m.consent_confirmed_at, m.audio_delete_after, m.speaker_source,
                   (m.audio_path is not null and m.audio_delete_after > now() and m.status <> 'uploading') as audio_available,
                   (select d.id from public.documents d where d.meeting_id = m.id and d.status = 'ready') as document_id
            from public.meetings m left join public.profiles c on c.id = m.consent_confirmed_by where m.id = %s
            """, (meeting_id,))
        extra = await cur.fetchone()
        if extra is None:
            raise _not_found()
        cur = await conn.execute(
            "select idx, start_s, end_s, speaker_label, speaker_member_id, text from public.transcript_segments "
            "where meeting_id = %s order by idx", (meeting_id,))
        segments = [SegmentOut.model_validate(r) for r in await cur.fetchall()]
        minutes = await latest_minutes(conn, meeting_id)
        cur = await conn.execute(
            "select n.version, n.created_at, n.created_by, p.full_name as created_by_name from public.meeting_minutes n "
            "left join public.profiles p on p.id = n.created_by where n.meeting_id = %s order by n.version desc",
            (meeting_id,))
        versions = [MinutesVersion(**_version(r)) for r in await cur.fetchall()]
        actions = [ActionItemOut.model_validate(r) for r in await load_actions(conn, meeting_id)]
    return MeetingDetail(
        **meeting.model_dump(), **extra, segments=segments, versions=versions, action_items=actions,
        minutes=MinutesOut(**_version(minutes), language=minutes["language"], data=minutes["data"]) if minutes else None,
    )


@router.get("/{meeting_id}/audio-url")
async def audio_url(meeting_id: UUID, user: User, pool: Pool, storage: Storage, settings: AppSettings) -> AudioUrlOut:
    """A link for the player, valid for one long listening session. Storage checks the read rule, which
    includes the retention date."""
    async with user_connection(pool, user.claims) as conn:
        await _meeting(conn, meeting_id)
        cur = await conn.execute("select audio_path from public.meetings where id = %s", (meeting_id,))
        row = await cur.fetchone()
    gone = _error(status.HTTP_410_GONE, "audio_missing", "The recording is no longer available.")
    if row is None or not row["audio_path"]:
        raise gone
    expires_in = settings.meeting_max_minutes * 60
    try:
        url = await storage.create_signed_url(row["audio_path"], expires_in_s=expires_in, access_token=user.access_token)
    except StorageNotFoundError as exc:
        raise gone from exc
    except StorageError as exc:
        raise _error(status.HTTP_502_BAD_GATEWAY, "storage_failed", "Could not load the recording.") from exc
    return AudioUrlOut(url=url, expires_in=expires_in)


@router.delete("/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_meeting(meeting_id: UUID, user: User, pool: Pool, storage: Storage) -> Response:
    """Recording, transcript, minutes, action items and the search index."""
    async with user_connection(pool, user.claims) as conn:
        meeting = await _meeting(conn, meeting_id)
        cur = await conn.execute("select audio_path from public.meetings where id = %s", (meeting_id,))
        row = await cur.fetchone()
    if not meeting.can_delete:
        raise _error(status.HTTP_403_FORBIDDEN, "not_allowed", "Only its creator or an admin can delete a meeting.")
    await _delete(pool, storage, user, meeting_id, row["audio_path"] if row else None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _delete(pool: DbPool, storage: StorageClient, user: CurrentUser, meeting_id: UUID, path: str | None) -> None:
    if path:
        try:  # the file first: without its row nobody could find (or delete) it any more
            await storage.remove([path], access_token=user.access_token)
        except StorageError as exc:
            logger.error("meeting_delete_storage_failed id=%s status=%s", meeting_id, exc.status_code)
            raise _error(status.HTTP_502_BAD_GATEWAY, "storage_failed", "Could not delete the recording. Try again.") from exc
    async with user_connection(pool, user.claims) as conn:
        await conn.execute("delete from public.meetings where id = %s", (meeting_id,))


@router.get("/{meeting_id}/docx")
async def download_docx(meeting_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        content = await _content(conn, meeting_id)
    name = f"회의록_{content.title}_{content.meeting_date.isoformat()}.docx"
    disposition = f"attachment; filename=\"minutes.docx\"; filename*=UTF-8''{quote(name, safe='')}"
    return Response(content=minutes_docx(content), media_type=DOCX_MIME, headers={"Content-Disposition": disposition})


# --- edits -------------------------------------------------------------------------------------------


@router.post("/{meeting_id}/speakers", status_code=status.HTTP_204_NO_CONTENT)
async def change_speaker(meeting_id: UUID, body: SpeakerChange, user: User, pool: Pool, worker: Worker) -> Response:
    """One change for the transcript, the action items and the minutes text (as a new version)."""
    async with user_connection(pool, user.claims) as conn:
        await _ready(conn, meeting_id)
        name = " ".join((body.name or "").split())
        if body.member_id:
            await _check_members(conn, [body.member_id])
            cur = await conn.execute("select full_name from public.profiles where id = %s", (body.member_id,))
            person = await cur.fetchone()
            name = (person["full_name"] if person else None) or name
        if not name:
            raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "name_required", "Enter a name.")
        name = name[:60]
        member_id = body.member_id
        if member_id is None:  # merging into a speaker who is linked already: keep that link
            cur = await conn.execute(
                "select speaker_member_id from public.transcript_segments where meeting_id = %s and speaker_label = %s limit 1",
                (meeting_id, name))
            other = await cur.fetchone()
            member_id = other["speaker_member_id"] if other and name != body.label else None
        cur = await conn.execute(
            "update public.transcript_segments set speaker_label = %s, speaker_member_id = %s "
            "where meeting_id = %s and speaker_label = any(%s)",
            # A linked member whose name already stands there as plain text becomes one speaker with it.
            (name, member_id, meeting_id, [body.label, name]))
        if cur.rowcount == 0:
            raise _error(status.HTTP_404_NOT_FOUND, "speaker_not_found", "Speaker not found.")
        await conn.execute(
            "update public.action_items set owner_name = %s, owner_member_id = %s "
            "where meeting_id = %s and owner_name = %s", (name, member_id, meeting_id, body.label))
        minutes = await latest_minutes(conn, meeting_id)
        if minutes is not None:
            old = Minutes.model_validate(minutes["data"])
            new = rename_in_minutes(old, body.label, name)
            if new != old:
                await add_minutes(conn, meeting_id, new, minutes["language"], user.user_id)
    await _reindex(pool, worker, meeting_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def rename_in_minutes(minutes: Minutes, old: str, new: str) -> Minutes:
    """"화자 1" -> "김민수" everywhere in the text, but never inside "화자 12"."""
    pattern = re.compile(rf"(?<!\w){re.escape(old)}(?!\d)(?:(은|는|이|가|을|를|과|와)(?=[\s.,)]|$))?")
    closed = "가" <= new[-1] <= "힣" and (ord(new[-1]) - ord("가")) % 28 > 0  # ends in a consonant

    def replace(match: re.Match[str]) -> str:
        particle = match.group(1)
        pair = next((p for p in ("은는", "이가", "을를", "과와") if particle and particle in p), "")
        return new + (pair[0] if closed else pair[1]) if pair else new

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return pattern.sub(replace, value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    renamed = Minutes.model_validate(walk(minutes.model_dump(mode="json")))
    return renamed.model_copy(update={"attendees": list(dict.fromkeys(renamed.attendees))})  # merged speakers


@router.get("/{meeting_id}/minutes/{version}")
async def get_minutes(meeting_id: UUID, version: int, user: User, pool: Pool) -> MinutesOut:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select n.version, n.data, n.language, n.created_at, n.created_by, p.full_name as created_by_name "
            "from public.meeting_minutes n left join public.profiles p on p.id = n.created_by "
            "where n.meeting_id = %s and n.version = %s", (meeting_id, version))
        row = await cur.fetchone()
    if row is None:
        raise _not_found()
    return MinutesOut(**_version(row), language=row["language"], data=row["data"])


@router.put("/{meeting_id}/minutes")
async def save_minutes(meeting_id: UUID, body: MinutesSave, user: User, pool: Pool, worker: Worker) -> MinutesOut:
    conflict = _error(status.HTTP_409_CONFLICT, "minutes_changed", "Somebody else saved these minutes. Reload the page.")
    try:
        async with user_connection(pool, user.claims) as conn:
            await _ready(conn, meeting_id)
            current = await latest_minutes(conn, meeting_id)
            if current is None or current["version"] != body.base_version:
                raise conflict
            await add_minutes(conn, meeting_id, body.data, current["language"], user.user_id)
            saved = await latest_minutes(conn, meeting_id)
    except pg_errors.UniqueViolation as exc:  # saved in the same moment
        raise conflict from exc
    assert saved is not None
    await _reindex(pool, worker, meeting_id)
    return MinutesOut(**_version(saved), language=saved["language"], data=saved["data"])


async def _action(conn: DbConnection, meeting_id: UUID, action_id: UUID) -> ActionItemOut:
    row = next((a for a in await load_actions(conn, meeting_id) if a["id"] == action_id), None)
    if row is None:
        raise _error(status.HTTP_404_NOT_FOUND, "action_not_found", "Action item not found.")
    return ActionItemOut.model_validate(row)


@router.post("/{meeting_id}/actions", status_code=status.HTTP_201_CREATED)
async def add_action(meeting_id: UUID, body: ActionItemFields, user: User, pool: Pool, worker: Worker) -> ActionItemOut:
    async with user_connection(pool, user.claims) as conn:
        await _ready(conn, meeting_id)
        await _check_members(conn, [body.owner_member_id] if body.owner_member_id else [])
        cur = await conn.execute(
            """
            insert into public.action_items (meeting_id, position, owner_member_id, owner_name, task, due_date, status)
            select %s, coalesce(max(position), -1) + 1, %s, %s, %s, %s, %s from public.action_items where meeting_id = %s
            returning id
            """,
            (meeting_id, body.owner_member_id, body.owner_name or None, body.task, body.due_date, body.status, meeting_id))
        row = await cur.fetchone()
        assert row is not None
        action = await _action(conn, meeting_id, row["id"])
    await _reindex(pool, worker, meeting_id)
    return action


@router.patch("/{meeting_id}/actions/{action_id}")
async def update_action(
    meeting_id: UUID, action_id: UUID, body: ActionItemPatch, user: User, pool: Pool, worker: Worker
) -> ActionItemOut:
    changes = body.model_dump(exclude_unset=True)
    for required in ("task", "status"):
        if changes.get(required, "") is None:
            del changes[required]
    async with user_connection(pool, user.claims) as conn:
        before = await _action(conn, meeting_id, action_id)
        if changes:
            if changes.get("owner_member_id"):
                await _check_members(conn, [changes["owner_member_id"]])
            values = {**before.model_dump(), **changes}
            if "owner_name" in changes or "owner_member_id" in changes:
                values["owner_confirmed"] = True  # a person chose or confirmed the owner
            await conn.execute(
                "update public.action_items set owner_member_id = %(owner_member_id)s, owner_name = %(owner_name)s, "
                "owner_confirmed = %(owner_confirmed)s, task = %(task)s, due_date = %(due_date)s, status = %(status)s where id = %(id)s", values)
        action = await _action(conn, meeting_id, action_id)
    if changes:
        await _reindex(pool, worker, meeting_id)
    return action


@router.delete("/{meeting_id}/actions/{action_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_action(meeting_id: UUID, action_id: UUID, user: User, pool: Pool, worker: Worker) -> Response:
    async with user_connection(pool, user.claims) as conn:
        await _action(conn, meeting_id, action_id)
        await conn.execute("delete from public.action_items where id = %s", (action_id,))
    await _reindex(pool, worker, meeting_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- email and calendar: the agent's tools with the agent's approval ----------------------------------


async def _participant_emails(conn: DbConnection, meeting_id: UUID, limit_: int) -> tuple[list[str], bool]:
    """Addresses of the participants who are members (guests have none here), and whether some were cut."""
    cur = await conn.execute(
        "select e.email from public.meetings m cross join lateral jsonb_array_elements(m.participants) x "
        "join public.org_member_emails() e on e.user_id::text = x.value ->> 'member_id' "
        "where m.id = %s order by e.email", (meeting_id,))
    emails = list(dict.fromkeys(r["email"] for r in await cur.fetchall() if r["email"]))
    return emails[:limit_], len(emails) > limit_


async def _propose(agent: AgentService, user: CurrentUser, request: str, team_id: UUID, tool: str, arguments: dict[str, Any]
                   ) -> dict[str, Any]:
    try:
        return await agent.propose(request, user.claims, [team_id], tool, arguments)
    except ActionRefusedError as exc:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "action_refused", str(exc)) from exc


@router.post("/{meeting_id}/email", dependencies=[Depends(limit("agent_day"))])
async def prepare_email(meeting_id: UUID, user: User, pool: Pool, agent: Agent, settings: AppSettings) -> PreparedAction:
    async with user_connection(pool, user.claims) as conn:
        content = await _content(conn, meeting_id)
        meeting = await _meeting(conn, meeting_id)
        emails, cut = await _participant_emails(conn, meeting_id, settings.agent_max_recipients)
    if not emails:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "no_recipients", "No participant is a member of your organization.")
    subject, body = minutes_email(content)
    approval = await _propose(agent, user, f"회의록 메일 보내기: {content.title}", meeting.team_id, "send_email",
                              {"to": emails, "subject": subject, "body": body})
    return PreparedAction(approval=approval, note="recipients_cut" if cut else None)


@router.post("/{meeting_id}/calendar", dependencies=[Depends(limit("agent_day"))])
async def prepare_calendar(meeting_id: UUID, user: User, pool: Pool, agent: Agent, settings: AppSettings) -> PreparedAction:
    """The next meeting as calendar event. Unknown date or time: a suggestion, marked as a guess."""
    async with user_connection(pool, user.claims) as conn:
        content = await _content(conn, meeting_id)
        meeting = await _meeting(conn, meeting_id)
        emails, cut = await _participant_emails(conn, meeting_id, settings.agent_max_recipients)
    following = content.minutes.next_meeting
    start, guessed = event_start(following.date if following else None, following.time if following else None,
                                 content.meeting_date)
    approval = await _propose(
        agent, user, f"다음 회의 일정 만들기: {content.title}", meeting.team_id, "create_calendar_event",
        {"title": content.title, "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
         "attendees": emails, "description": following.text if following else "", "send_invite": False})
    return PreparedAction(approval=approval, note="date_guessed" if guessed else "recipients_cut" if cut else None)


def event_start(day: date | None, clock: str | None, meeting_date: date) -> tuple[datetime, bool]:
    """(start in Korean time, was something guessed?). Guess: one week later, 10:00."""
    chosen = day or max(meeting_date + timedelta(days=7), seoul_today())
    return datetime.combine(chosen, time.fromisoformat(clock or "10:00"), tzinfo=SEOUL), day is None or clock is None
