"""The background part of an upload: what needs an AI model.

The score is already there (rules, at upload). This worker adds the profile, the portfolio review, the
summary and the interview questions. The queue is the table public.applicant_jobs and works like the
one of the meetings: claim with FOR UPDATE SKIP LOCKED, a claim that got old belongs to a dead
worker, a free-tier limit means "later", other errors are tried again and then the applicant is "failed".

It reads the BLINDED lines from the database. The original file was never stored, so no name,
birth date or photo can reach a model from here.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from app.activity import record_activity
from app.config import Settings
from apps.hiring.scoring import as_posting, score
from core.career.advice import summarize
from core.career.engine import CareerEngine
from core.career.portfolio.review import review_portfolio, wanted_skills
from core.career.portfolio.schemas import PortfolioReview
from core.career.questions import interview_questions
from core.career.reading import read_profile
from core.career.schemas import Line, Profile
from core.db import DbPool, service_connection
from core.llm.errors import AllModelsFailedError, LLMError
from core.llm.gateway import LLMGateway
from core.observability.usage import usage_scope

logger = logging.getLogger(__name__)
RETRY_MINUTES = (1, 4, 15)
PURGE_EVERY_S = 6 * 3600


@dataclass(frozen=True)
class Job:
    applicant_id: UUID
    batch_id: UUID
    user_id: UUID | None
    attempts: int
    run_after: datetime


class HiringWorker:
    def __init__(self, pool: DbPool, gateway: LLMGateway, engine: CareerEngine, settings: Settings) -> None:
        self.pool, self.gateway, self.engine, self.settings = pool, gateway, engine, settings
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._next_purge = 0.0

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="hiring-worker")

    def wake(self) -> None:
        self._wake.set()

    async def aclose(self) -> None:
        """Shutdown: a job in progress is given back and continues at the next start."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._purge()
                while await self.run_next():
                    pass
            except Exception:  # noqa: BLE001  (e.g. the database restarts: look again later)
                logger.exception("hiring_worker_error")
            try:
                await asyncio.wait_for(self._wake.wait(), self.settings.hiring_worker_poll_s)
            except TimeoutError:
                pass

    async def _purge(self) -> None:
        """Retention needs nobody to remember it: the applicants of long closed openings are deleted."""
        now = asyncio.get_running_loop().time()
        if now < self._next_purge:
            return
        async with service_connection(self.pool) as conn:
            cur = await conn.execute("select public.purge_expired_applicants(%s) as n", (self.settings.hiring_retention_days,))
            row = await cur.fetchone()
        self._next_purge = now + PURGE_EVERY_S
        if row and row["n"]:
            logger.info("applicants_purged count=%d", row["n"])

    async def run_next(self, applicant_id: UUID | None = None) -> bool:
        """Claim one due job and run it. One at a time: the free quota is shared with everything else.
        `applicant_id`: only this one (tests)."""
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                """
                update public.applicant_jobs set claimed_at = now()
                where applicant_id = (
                  select applicant_id from public.applicant_jobs
                  where run_after <= now() and (claimed_at is null or claimed_at < now() - make_interval(secs => %s))
                    and (%s::uuid is null or applicant_id = %s)
                  order by run_after limit 1 for update skip locked
                )
                returning applicant_id, batch_id, user_id, attempts, run_after
                """,
                (self.settings.hiring_job_stale_s, applicant_id, applicant_id),
            )
            row = await cur.fetchone()
        if row is None:
            return False
        job = Job(**row)
        try:
            await self._run(job)
        except asyncio.CancelledError:
            await asyncio.shield(self._postpone(job, 0, job.attempts))
            raise
        except AllModelsFailedError as err:
            if err.retry_after_s:  # a free-tier limit is not an error
                await self._postpone(job, err.retry_after_s + 5, job.attempts)
            else:
                await self._retry(job, "ai_failed")
        except LLMError:
            await self._retry(job, "ai_failed")
        except Exception:  # noqa: BLE001
            logger.exception("applicant_job_crashed id=%s", job.applicant_id)
            await self._retry(job, "unexpected")
        return True

    async def _load(self, applicant_id: UUID) -> tuple[dict[str, Any], dict[str, Any], list[str], str | None] | None:
        async with service_connection(self.pool) as conn:
            cur = await conn.execute("select * from public.applicants where id = %s", (applicant_id,))
            applicant = await cur.fetchone()
            if applicant is None:
                return None
            cur = await conn.execute("select * from public.job_openings where id = %s", (applicant["opening_id"],))
            opening = await cur.fetchone()
            cur = await conn.execute("select full_name, links from public.applicant_identities where applicant_id = %s", (applicant_id,))
            identity = await cur.fetchone()
        assert opening is not None  # foreign key
        return dict(applicant), dict(opening), identity["links"] if identity else [], identity["full_name"] if identity else None

    async def _run(self, job: Job) -> None:
        loaded = await self._load(job.applicant_id)
        if loaded is None:  # deleted meanwhile
            return
        applicant, opening, links, name = loaded
        lines = [Line.model_validate(x) for x in applicant["lines"]]
        posting = as_posting(opening)
        with usage_scope(org_id=applicant["org_id"], team_id=None, user_id=job.user_id):
            profile = (Profile.model_validate(applicant["profile"]) if applicant["profile"]
                       else await read_profile(self.gateway, lines, len(links)))
            portfolio = PortfolioReview.model_validate(applicant["portfolio"]) if applicant["portfolio"] else None
            texts: dict[str, tuple[str, str]] = {}
            if links and portfolio is None:
                # `name` only tells the reader what to remove from the pages it fetches.
                found = await self.engine.portfolio_reader(self.engine.scanner()).read(links, wanted_skills(posting), name=name, blind=True)
                texts = {ref: (m.title, t) for m in found.materials for ref, t in m.texts.items() if not ref.endswith((":files", ":description"))}
                portfolio = await review_portfolio(self.gateway, found.materials, found.coverage, posting)
            result = score(opening, lines, self.engine.weights, portfolio.rating if portfolio else None)
            summary = await summarize(self.gateway, posting, result, lines)
            questions = await interview_questions(self.gateway, posting, result, lines, outlines=False, portfolio=texts)
        async with service_connection(self.pool) as conn:
            # "Re-score" during this run moved run_after: then this result is out of date and the job runs again.
            await conn.execute("select 1 from public.applicants where id = %s for update", (job.applicant_id,))
            cur = await conn.execute("delete from public.applicant_jobs where applicant_id = %s and run_after = %s returning applicant_id",
                                     (job.applicant_id, job.run_after))
            if await cur.fetchone() is None:
                await conn.execute("update public.applicant_jobs set claimed_at = null where applicant_id = %s", (job.applicant_id,))
                return
            await conn.execute(
                """
                update public.applicants set status = 'ready', error_code = null, match = %s, total = %s, scored_at = now(),
                       profile = %s, portfolio = %s, summary = %s, questions = %s
                where id = %s
                """,
                (Jsonb(result.model_dump()), result.total, Jsonb(profile.model_dump()), Jsonb(portfolio.model_dump()) if portfolio else None,
                 Jsonb(summary.model_dump()), Jsonb([q.model_dump() for q in questions]), job.applicant_id),
            )
        await self._notify(job)

    async def _postpone(self, job: Job, seconds: float, attempts: int) -> None:
        async with service_connection(self.pool) as conn:
            await conn.execute("update public.applicant_jobs set claimed_at = null, attempts = %s, "
                               "run_after = now() + make_interval(secs => %s) where applicant_id = %s", (attempts, seconds, job.applicant_id))

    async def _retry(self, job: Job, code: str) -> None:
        attempts = job.attempts + 1
        if attempts < self.settings.hiring_job_max_attempts:
            await self._postpone(job, RETRY_MINUTES[min(attempts, len(RETRY_MINUTES)) - 1] * 60, attempts)
            return
        async with service_connection(self.pool) as conn:
            # The score stays. "Re-score" queues the applicant again.
            await conn.execute("update public.applicants set status = 'failed', error_code = %s where id = %s", (code, job.applicant_id))
            await conn.execute("update public.applicant_jobs set claimed_at = null, run_after = 'infinity' where applicant_id = %s", (job.applicant_id,))
        await self._notify(job)

    async def _notify(self, job: Job) -> None:
        """One notification per upload, after its last applicant."""
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "select count(*) filter (where run_after <> 'infinity') as waiting, count(*) as failed "
                "from public.applicant_jobs where batch_id = %s", (job.batch_id,))
            left = await cur.fetchone()
            cur = await conn.execute("select org_id, opening_id from public.applicants where id = %s", (job.applicant_id,))
            row = await cur.fetchone()
            if left is None or left["waiting"] or row is None or job.user_id is None:
                return
            await conn.execute("delete from public.applicant_jobs where batch_id = %s", (job.batch_id,))
        failed = left["failed"] > 0
        await record_activity(self.pool, "applicants_failed" if failed else "applicants_processed", row["org_id"], user_id=job.user_id,
                              opening_id=row["opening_id"], reason="ai_failed" if failed else None)
