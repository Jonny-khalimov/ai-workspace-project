"""The meeting job: recording -> transcript -> speakers -> minutes -> search index.

RESUMABLE. Everything a step produces is saved before the next one starts, and the job row remembers
the step (public.meeting_jobs). So after a crash, a deploy or a used-up free quota the job goes on
where it stopped; for the transcription that is the first 10-minute piece without a saved result.

The queue is the table itself:
  claim      one UPDATE ... FOR UPDATE SKIP LOCKED: two workers can never take the same job
  heartbeat  claimed_at is refreshed every minute; a claim older than that belongs to a dead worker
  wait       a free-tier limit is not an error: run_after = when the limit is over
  retry      other errors are tried again (after 1, then 4 minutes), then the meeting is "failed"

Who it runs as: the meeting's creator (their RLS identity, see user_connection). The recording is
read through the signed URL that was made with the creator's own login, so no service-role key.
"""

import asyncio
import logging
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from app.activity import record_activity
from app.config import Settings
from apps.documents.processing import guard_config
from apps.meetings.indexing import finish_index, index_meeting
from apps.meetings.minutes import MeetingFacts, MinutesWriter, finish
from apps.meetings.owners import Person
from apps.meetings.store import (
    add_minutes,
    latest_minutes,
    load_segments,
    organization_people,
    participant_names,
    replace_actions,
    save_speakers,
    save_transcript,
)
from core.audio.chunks import clean_segments, join_chunks, plan_chunks
from core.audio.detect import HEAD_BYTES, detect_audio
from core.audio.ffmpeg import AudioError, Ffmpeg
from core.audio.models import Segment
from core.audio.speakers import label_speakers
from core.auth import CurrentUser
from core.db import DbConnection, DbPool, service_connection, user_connection
from core.llm.errors import AllModelsFailedError, LLMError
from core.llm.gateway import LLMGateway
from core.llm.types import AudioInput
from core.observability.usage import usage_scope
from core.security.guard import GuardConfig

logger = logging.getLogger(__name__)

CLAIM_STALE_S = 180
HEARTBEAT_S = 60.0
RETRY_MINUTES = (1, 4, 15)


class JobError(Exception):
    """Trying again can't help: the meeting is marked as failed with this reason code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class WorkerOptions:
    max_upload_bytes: int = 50 * 1024 * 1024
    max_seconds: float = 7200.0
    chunk_s: float = 600.0
    overlap_s: float = 2.0
    stt_timeout_s: float = 120.0
    diarization_window_s: float = 3600.0
    minutes_budget_ratio: float = 0.8
    poll_s: float = 15.0
    max_attempts: int = 3
    ffmpeg: Ffmpeg = field(default_factory=Ffmpeg)
    guard: GuardConfig | None = None

    @classmethod
    def from_settings(cls, s: Settings) -> "WorkerOptions":
        return cls(
            max_upload_bytes=s.meeting_max_upload_mb * 1024 * 1024, max_seconds=s.meeting_max_minutes * 60.0,
            chunk_s=s.stt_chunk_s, overlap_s=s.stt_overlap_s, stt_timeout_s=s.stt_timeout_s,
            diarization_window_s=s.diarization_window_s, minutes_budget_ratio=s.minutes_budget_ratio,
            poll_s=s.meeting_worker_poll_s, max_attempts=s.meeting_job_max_attempts,
            ffmpeg=Ffmpeg(s.ffmpeg_path, s.ffmpeg_timeout_s),
            guard=guard_config(s) if s.injection_guard_enabled else None,
        )


@dataclass
class Job:
    """One claimed job plus what its steps share."""

    meeting: dict[str, Any]
    audio_url: str
    step: str
    answer_language: str
    attempts: int
    run_after: datetime
    user: CurrentUser
    folder: Path
    speech: tuple[Path, float] | None = None  # the converted recording and its duration

    @property
    def id(self) -> UUID:
        return self.meeting["id"]  # type: ignore[no-any-return]


class MeetingWorker:
    def __init__(self, pool: DbPool, gateway: LLMGateway, options: WorkerOptions,
                 http: httpx.AsyncClient | None = None) -> None:
        self.pool = pool
        self.gateway = gateway
        self.options = options
        self._http = http or httpx.AsyncClient(timeout=60.0)
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    # --- the loop ------------------------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="meeting-worker")

    def wake(self) -> None:
        """A new job is ready: don't wait for the next look at the table."""
        self._wake.set()

    def wake_in(self, seconds: float) -> None:
        asyncio.get_running_loop().call_later(seconds + 0.1, self._wake.set)

    async def aclose(self) -> None:
        """Shutdown. A job in progress is cancelled and given back, so the next start continues it."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._http.aclose()

    async def _loop(self) -> None:
        while True:
            self._wake.clear()  # before looking: a job that arrives while we look wakes us again
            try:
                while await self.run_next():
                    pass
            except Exception:  # noqa: BLE001  (e.g. the database restarts: look again later)
                logger.exception("meeting_worker_error")
            try:
                await asyncio.wait_for(self._wake.wait(), self.options.poll_s)
            except TimeoutError:
                pass

    async def run_next(self, meeting_id: UUID | None = None) -> bool:
        """Claim one due job and run it. One at a time: a long recording needs memory and quota.
        `meeting_id`: only this one (tests)."""
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                """
                update public.meeting_jobs set claimed_at = now()
                where meeting_id = (
                  select meeting_id from public.meeting_jobs
                  where step <> 'done' and run_after <= now()
                    and (claimed_at is null or claimed_at < now() - make_interval(secs => %s))
                    and (%s::uuid is null or meeting_id = %s)
                  order by run_after limit 1 for update skip locked
                )
                returning meeting_id, audio_url, step, answer_language, attempts, run_after
                """,
                (CLAIM_STALE_S, meeting_id, meeting_id),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            cur = await conn.execute("select * from public.meetings where id = %s", (row["meeting_id"],))
            meeting = await cur.fetchone()
        assert meeting is not None  # foreign key
        creator = meeting["created_by"]
        user = CurrentUser(user_id=creator or UUID(int=0), email=None,
                           claims={"sub": str(creator), "role": "authenticated"})
        with tempfile.TemporaryDirectory(prefix="meeting-") as folder:
            job = Job(dict(meeting), row["audio_url"], row["step"], row["answer_language"], row["attempts"],
                      row["run_after"], user, Path(folder))
            heartbeat = asyncio.create_task(self._heartbeat(job.id))
            try:
                with usage_scope(org_id=meeting["org_id"], team_id=None if meeting["owner_id"] else meeting["team_id"],
                                 user_id=creator):
                    await self._run(job)
            except asyncio.CancelledError:
                await asyncio.shield(self._release(job.id))
                raise
            finally:
                heartbeat.cancel()
        return True

    async def _heartbeat(self, meeting_id: UUID) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            async with service_connection(self.pool) as conn:
                await conn.execute("update public.meeting_jobs set claimed_at = now() where meeting_id = %s", (meeting_id,))

    async def _run(self, job: Job) -> None:
        try:
            if job.meeting["created_by"] is None:
                raise JobError("no_access")
            if job.step == "transcribe":
                await self._transcribe(job)
            if job.step == "diarize":
                await self._diarize(job)
            if job.step == "minutes":
                await self._write_minutes(job)
            await self._index(job)
        except JobError as err:
            await self._fail(job, err.code)
        except AudioError as err:
            logger.warning("meeting_audio_error id=%s code=%s detail=%s", job.id, err.code, err)
            await self._fail(job, err.code)
        except AllModelsFailedError as err:
            if err.retry_after_s:
                await self._wait(job, err.retry_after_s)
            else:
                logger.warning("meeting_llm_error id=%s step=%s error=%s", job.id, job.step, err)
                await self._retry(job, "stt_failed" if err.task == "stt" else "ai_failed")
        except (LLMError, httpx.HTTPError) as err:
            logger.warning("meeting_step_error id=%s step=%s error=%s", job.id, job.step, type(err).__name__)
            await self._retry(job, "ai_failed" if isinstance(err, LLMError) else "audio_download_failed")
        except Exception:  # noqa: BLE001
            logger.exception("meeting_job_crashed id=%s step=%s", job.id, job.step)
            await self._retry(job, "unexpected")

    # --- the steps -----------------------------------------------------------------------------

    async def _speech(self, job: Job) -> tuple[Path, float]:
        """The recording as 16 kHz mono FLAC. Downloaded and converted once per run of the job."""
        if job.speech is not None:
            return job.speech
        source, target = job.folder / "source", job.folder / "speech.flac"
        size = 0
        async with self._http.stream("GET", job.audio_url) as response:
            if response.status_code in (400, 401, 403, 404):
                raise JobError("audio_missing")  # deleted, or the signed link has expired
            response.raise_for_status()
            with source.open("wb") as file:
                async for block in response.aiter_bytes():
                    size += len(block)
                    if size > self.options.max_upload_bytes:
                        raise JobError("audio_too_big")
                    file.write(block)
        with source.open("rb") as file:
            audio_format = detect_audio(file.read(HEAD_BYTES))
        if audio_format is None:
            raise JobError("audio_wrong_type")
        duration = await self.options.ffmpeg.to_speech(source, audio_format, target, max_seconds=self.options.max_seconds)
        source.unlink()  # on Cloud Run the disk is memory
        if duration > self.options.max_seconds:
            raise JobError("audio_too_long")
        job.speech = (target, duration)
        return job.speech

    async def _transcribe(self, job: Job) -> None:
        await self._stage(job, "converting")
        speech, duration = await self._speech(job)
        chunks = plan_chunks(duration, self.options.chunk_s, self.options.overlap_s)
        async with service_connection(self.pool) as conn:
            cur = await conn.execute("select idx from public.meeting_audio_chunks where meeting_id = %s", (job.id,))
            done = {r["idx"] for r in await cur.fetchall()}
        await self._stage(job, "transcribing", duration_s=duration, chunks_total=len(chunks), chunks_done=len(done))
        for chunk in chunks:
            if chunk.idx in done:
                continue  # saved before the interruption
            piece = job.folder / f"chunk-{chunk.idx}.flac"
            await self.options.ffmpeg.cut(speech, chunk.start_s, chunk.end_s, piece)
            audio = AudioInput(data=piece.read_bytes(), mime_type="audio/flac", duration_s=chunk.end_s - chunk.start_s)
            piece.unlink()
            # No `prompt` (names, topic) for Whisper: in live tests a hint made it drop the last sentence,
            # and a lost sentence is worse than a misspelled name.
            result = await self.gateway.transcribe(audio, language=job.meeting["language"],
                                                   timeout_s=self.options.stt_timeout_s, max_wait_s=65.0)
            segments = clean_segments(result.segments, chunk.start_s)
            async with service_connection(self.pool) as conn:
                await conn.execute(
                    """
                    insert into public.meeting_audio_chunks (meeting_id, idx, start_s, end_s, segments, language, model)
                    values (%s, %s, %s, %s, %s, %s, %s) on conflict (meeting_id, idx) do nothing
                    """,
                    (job.id, chunk.idx, chunk.start_s, chunk.end_s, Jsonb([s.model_dump() for s in segments]),
                     result.language, result.model),
                )
                await conn.execute("update public.meeting_jobs set attempts = 0 where meeting_id = %s", (job.id,))
            job.attempts = 0
            done.add(chunk.idx)
            await self._stage(job, "transcribing", chunks_done=len(done))
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "select start_s, segments from public.meeting_audio_chunks where meeting_id = %s order by idx", (job.id,))
            rows = await cur.fetchall()
        joined = join_chunks([[Segment.model_validate(s) for s in r["segments"]] for r in rows], [r["start_s"] for r in rows])
        if not joined:
            raise JobError("no_speech")
        async with self._as_creator(job) as conn:
            await save_transcript(conn, job.id, joined)
        await self._next_step(job, "diarize")

    async def _diarize(self, job: Job) -> None:
        await self._stage(job, "diarizing")
        async with self._as_creator(job) as conn:
            segments = await load_segments(conn, job.id)

        async def cut(start_s: float, end_s: float) -> AudioInput:
            speech, _ = await self._speech(job)
            piece = job.folder / "window.ogg"
            await self.options.ffmpeg.cut_small(speech, start_s, end_s, piece)
            return AudioInput(data=piece.read_bytes(), mime_type="audio/ogg", duration_s=end_s - start_s)

        labels, source = await label_speakers(segments, cut, self.gateway, window_s=self.options.diarization_window_s)
        async with self._as_creator(job) as conn:
            await save_speakers(conn, job.id, labels)
            await conn.execute("update public.meetings set speaker_source = %s where id = %s", (source, job.id))
        await self._next_step(job, "minutes")

    async def _write_minutes(self, job: Job) -> None:
        await self._stage(job, "writing_minutes")
        async with self._as_creator(job) as conn:
            segments = await load_segments(conn, job.id)
            people = await organization_people(conn)
            exists = await latest_minutes(conn, job.id) is not None
        if not exists:  # never overwrite: somebody may have edited them already
            listed = job.meeting["participants"]
            ids = {p.get("member_id") for p in listed}
            facts = MeetingFacts(
                title=job.meeting["title"], meeting_date=job.meeting["meeting_date"],
                language="en" if job.answer_language == "en" else "ko",
                participant_names=participant_names(listed, people),
                participants=[p for p in people.members if str(p.member_id) in ids]
                + [Person(None, p["name"]) for p in listed if not p.get("member_id")],
                members=people.members,
            )
            draft = await MinutesWriter(self.gateway, budget_ratio=self.options.minutes_budget_ratio).write(segments, facts)
            minutes, actions = finish(draft, segments, facts)
            async with self._as_creator(job) as conn:  # one transaction: both or nothing
                await add_minutes(conn, job.id, minutes, facts.language, None)
                await replace_actions(conn, job.id, actions)
        await self._next_step(job, "index")

    async def _index(self, job: Job) -> None:
        first_time = job.meeting["status"] != "ready"  # false: an edit, only the index is refreshed
        if first_time:
            await self._stage(job, "indexing")
        document_id = await index_meeting(job.id, job.user, self.pool, self.gateway)
        if document_id is None:
            raise JobError("no_access")
        if first_time:
            async with self._as_creator(job) as conn:
                await conn.execute(
                    "update public.meetings set status = 'ready', processing_stage = null, waiting_until = null, "
                    "error_code = null where id = %s", (job.id,))
            await record_activity(self.pool, "meeting_processed", job.meeting["org_id"],
                                  user_id=job.user.user_id, meeting_id=job.id)
        await finish_index(document_id, job.user, self.pool, self.gateway, self.options.guard)
        async with service_connection(self.pool) as conn:
            # An edit during this run moved run_after: then the job stays due and the index is refreshed again.
            await conn.execute(
                """
                update public.meeting_jobs set claimed_at = null, attempts = 0,
                       step = case when run_after = %s then 'done' else step end
                where meeting_id = %s
                """,
                (job.run_after, job.id),
            )
            # The pieces are only needed to resume. The transcript has everything.
            await conn.execute("delete from public.meeting_audio_chunks where meeting_id = %s", (job.id,))
        logger.info("meeting_done id=%s first_time=%s", job.id, first_time)

    # --- state ---------------------------------------------------------------------------------

    @asynccontextmanager
    async def _as_creator(self, job: Job) -> AsyncIterator[DbConnection]:
        """RLS applies. A creator who lost access to the team can't continue the job."""
        async with user_connection(self.pool, job.user.claims) as conn:
            cur = await conn.execute("select 1 from public.meetings where id = %s", (job.id,))
            if await cur.fetchone() is None:
                raise JobError("no_access")
            yield conn

    async def _stage(self, job: Job, stage: str, **columns: float | int) -> None:
        extra = "".join(f", {name} = %({name})s" for name in columns)  # fixed names from this file only
        async with self._as_creator(job) as conn:
            await conn.execute(
                f"update public.meetings set status = 'processing', processing_stage = %(stage)s, waiting_until = null, "
                f"error_code = null{extra} where id = %(id)s",
                {"stage": stage, "id": job.id, **columns},
            )

    async def _next_step(self, job: Job, step: str) -> None:
        job.step = step
        async with service_connection(self.pool) as conn:
            await conn.execute("update public.meeting_jobs set step = %s, attempts = 0 where meeting_id = %s", (step, job.id))
        job.attempts = 0

    async def _release(self, meeting_id: UUID) -> None:
        async with service_connection(self.pool) as conn:
            await conn.execute("update public.meeting_jobs set claimed_at = null where meeting_id = %s", (meeting_id,))

    async def _postpone(self, job: Job, seconds: float, attempts: int) -> None:
        async with service_connection(self.pool) as conn:
            await conn.execute(
                "update public.meeting_jobs set claimed_at = null, attempts = %s, "
                "run_after = now() + make_interval(secs => %s) where meeting_id = %s", (attempts, seconds, job.id))
            if job.meeting["status"] != "ready":
                await conn.execute("update public.meetings set waiting_until = now() + make_interval(secs => %s) "
                                   "where id = %s", (seconds, job.id))

    async def _wait(self, job: Job, seconds: float) -> None:
        """A free-tier limit: not an error, and not counted as an attempt."""
        logger.info("meeting_waits_for_quota id=%s step=%s seconds=%.0f", job.id, job.step, seconds)
        await self._postpone(job, seconds + 5, job.attempts)

    async def _retry(self, job: Job, code: str) -> None:
        attempts = job.attempts + 1
        if attempts >= self.options.max_attempts:
            await self._fail(job, code)
            return
        await self._postpone(job, RETRY_MINUTES[min(attempts, len(RETRY_MINUTES)) - 1] * 60, attempts)

    async def _fail(self, job: Job, code: str) -> None:
        """Backend rights on purpose: the reason may be that the creator can't see the meeting any more."""
        logger.warning("meeting_failed id=%s step=%s code=%s", job.id, job.step, code)
        first_time = job.meeting["status"] != "ready"
        async with service_connection(self.pool) as conn:
            # Parked, not deleted: "Try again" sets run_after and continues with the same step.
            await conn.execute("update public.meeting_jobs set claimed_at = null, attempts = 0, run_after = 'infinity' "
                               "where meeting_id = %s", (job.id,))
            if first_time:  # a failed index refresh must not hide a finished meeting
                await conn.execute("update public.meetings set status = 'failed', processing_stage = null, "
                                   "waiting_until = null, error_code = %s where id = %s", (code, job.id))
        if first_time and job.meeting["created_by"]:
            await record_activity(self.pool, "meeting_failed", job.meeting["org_id"], user_id=job.user.user_id,
                                  meeting_id=job.id, reason=code)
