"""HR tool: job openings, applicants, ranking. For admins and members with the hiring permission.

GET    /hiring/info                        legal notes, retention and upload limits
POST   /hiring/criteria                    JD text -> criteria (the AI suggests, HR edits)
GET    /hiring/openings                    POST: create
GET    /hiring/openings/{id}               PATCH: edit, close, reopen   DELETE: with all applicants
GET    /hiring/openings/{id}/applicants    the ranking
POST   /hiring/openings/{id}/rescore       use the current criteria for everybody
POST   /hiring/applicants                  upload resumes (form field opening_id)
GET    /hiring/applicants/{id}             the blinded details (writes the audit log)   DELETE
POST   /hiring/applicants/{id}/identity    name and contact data (writes the audit log)
GET    /hiring/applicants/{id}/export      PDF or DOCX (writes the audit log)
GET    /hiring/audit                       admins only

On purpose there is NO endpoint that rejects, invites or emails an applicant, and no parameter that
sorts or filters by anything but the score: people decide, and only job-related data is there.

Reads and deletes run as the user, so the database decides who sees what (RLS). Applicants are written
with backend rights, after the opening was read as the user.
"""

import asyncio
import logging
from datetime import timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from psycopg.types.json import Jsonb

from app.config import Settings, get_settings
from app.db_errors import raise_db_error
from app.teams import require_admin
from apps.hiring.export import export_applicant
from apps.hiring.schemas import (
    ApplicantOut,
    ApplicantRow,
    AuditEntry,
    ExtractedCriteria,
    ExtractRequest,
    HiringInfo,
    IdentityOut,
    LegalNote,
    OpeningCreate,
    OpeningOut,
    OpeningUpdate,
    RejectedFile,
    UploadResult,
)
from apps.hiring.scoring import ProtectedCriterionError, score, tidy_criteria
from apps.hiring.worker import HiringWorker
from core.auth import CurrentUser, get_current_user
from core.career.engine import CareerEngine
from core.career.legal import get_legal
from core.career.portfolio.schemas import PortfolioReview
from core.career.privacy import MaskedResume, mentions_protected
from core.career.reading import drop_injections, posting_lines, prepare_resume, read_file, read_posting
from core.career.schemas import Language, Line, Requirement
from core.db import DbConnection, DbPool, get_pool, service_connection, user_connection
from core.export.report import MEDIA
from core.ingestion.errors import IngestionError
from core.ingestion.images import detect_image
from core.llm.errors import LLMError
from core.ratelimit import RateLimiter, configured_limits, enforce, get_rate_limiter, limit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/hiring", tags=["hiring"])
MB = 1024 * 1024


async def get_hiring_user(
    user: Annotated[CurrentUser, Depends(get_current_user)], pool: Annotated[DbPool, Depends(get_pool)]
) -> CurrentUser:
    """A clear 403 for everybody else. The database refuses anyway (policies and functions)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select public.can_hire() as ok")
        row = await cur.fetchone()
    if not row or not row["ok"]:
        raise _error(status.HTTP_403_FORBIDDEN, "not_hiring", "You need the hiring permission. An admin can grant it.")
    return user


def get_engine(request: Request) -> CareerEngine:
    engine: CareerEngine = request.app.state.career_engine
    return engine


def get_worker(request: Request) -> HiringWorker:
    worker: HiringWorker = request.app.state.hiring_worker
    return worker


User = Annotated[CurrentUser, Depends(get_hiring_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Engine = Annotated[CareerEngine, Depends(get_engine)]
Worker = Annotated[HiringWorker, Depends(get_worker)]
AppSettings = Annotated[Settings, Depends(get_settings)]

ROW = "id, number, status, error_code, total, match, has_links, injection_flagged, created_at"


def _error(http_status: int, code: str, message: str) -> HTTPException:
    return HTTPException(http_status, {"code": code, "message": message})


def _not_found(what: str) -> HTTPException:  # missing or hidden by RLS: the same answer
    return _error(status.HTTP_404_NOT_FOUND, f"{what}_not_found", f"{what.capitalize()} not found.")


def _checked(criteria: list[Requirement]) -> list[Requirement]:
    try:
        return tidy_criteria(criteria)
    except ProtectedCriterionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {
            "code": "protected_criterion", "criterion": exc.text[:100],
            "message": "A criterion must be about the job, not about age, sex, family, origin, school or appearance."}) from exc


# --- openings ------------------------------------------------------------------------------------


@router.get("/info")
async def info(user: User, settings: AppSettings) -> HiringInfo:
    legal = get_legal()
    notes = []
    for id_, rule in legal.rules.items():
        cited = [(legal.sources[s], article) for s, article in rule.articles]
        notes.append(LegalNote(id=id_, text=rule.text, sources=[
            {"title_ko": s.title.ko, "title_en": s.title.en, "article": article, "url": s.url} for s, article in cited]))
    return HiringInfo(reviewed_on=legal.reviewed_on, retention_days=settings.hiring_retention_days, notes=notes,
                      max_files=settings.hiring_max_resumes_per_upload, max_file_mb=settings.career_max_file_mb)


@router.post("/criteria", dependencies=[Depends(limit("hiring_upload_hour"))])
async def extract_criteria(body: ExtractRequest, user: User, engine: Engine) -> ExtractedCriteria:
    """A suggestion: nothing is saved until HR has checked it and creates the opening."""
    try:
        lines, _ = await drop_injections(engine.scanner(), posting_lines(body.description))
        posting = await read_posting(engine.gateway, "\n".join(line.text for line in lines))
    except LLMError as exc:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "hiring_ai_busy", "The AI service is busy. You can enter the criteria yourself.") from exc
    blocked = [r.text for r in posting.requirements if mentions_protected(r.text)]
    return ExtractedCriteria(title=posting.title, criteria=[r for r in posting.requirements if r.text not in blocked],
                             min_years=posting.min_years, education=posting.education, blocked=blocked)


OPENINGS = """
    select o.*, count(a.id) as applicants, count(a.id) filter (where a.status = 'processing') as processing,
           coalesce(bool_or(a.scored_at < o.criteria_changed_at), false) as needs_rescore
    from public.job_openings o left join public.applicants a on a.opening_id = o.id
"""


def _opening(row: dict[str, Any], settings: Settings) -> OpeningOut:
    closed = row["closed_at"]
    return OpeningOut.model_validate({**row, "delete_on": (closed + timedelta(days=settings.hiring_retention_days)).date() if closed else None})


async def _load_opening(conn: DbConnection, opening_id: UUID) -> dict[str, Any]:
    cur = await conn.execute(f"{OPENINGS} where o.id = %s group by o.id", (opening_id,))
    row = await cur.fetchone()
    if row is None:
        raise _not_found("opening")
    return dict(row)


@router.get("/openings")
async def list_openings(user: User, pool: Pool, settings: AppSettings) -> list[OpeningOut]:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(f"{OPENINGS} group by o.id order by (o.status = 'open') desc, o.created_at desc limit 200")
        return [_opening(dict(r), settings) for r in await cur.fetchall()]


@router.post("/openings", status_code=status.HTTP_201_CREATED)
async def create_opening(body: OpeningCreate, user: User, pool: Pool, settings: AppSettings) -> OpeningOut:
    criteria = _checked(body.criteria)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            insert into public.job_openings (org_id, title, description, criteria, min_years, education, portfolio_weight, created_by)
            values (public.current_org_id(), %s, %s, %s, %s, %s, %s, auth.uid()) returning id
            """,
            (body.title, body.description, Jsonb([c.model_dump() for c in criteria]), body.min_years, body.education, body.portfolio_weight),
        )
        row = await cur.fetchone()
        assert row is not None
        return _opening(await _load_opening(conn, row["id"]), settings)


@router.get("/openings/{opening_id}")
async def read_opening(opening_id: UUID, user: User, pool: Pool, settings: AppSettings) -> OpeningOut:
    async with user_connection(pool, user.claims) as conn:
        return _opening(await _load_opening(conn, opening_id), settings)


@router.patch("/openings/{opening_id}")
async def update_opening(opening_id: UUID, body: OpeningUpdate, user: User, pool: Pool, settings: AppSettings) -> OpeningOut:
    changes: dict[str, Any] = body.model_dump(exclude_unset=True, exclude={"criteria"})
    changes = {k: v for k, v in changes.items() if v is not None or k == "min_years"}  # only min_years may become empty
    if body.criteria is not None:
        changes["criteria"] = Jsonb([c.model_dump() for c in _checked(body.criteria)])
    async with user_connection(pool, user.claims) as conn:
        if changes:  # the names come from OpeningUpdate, never from the request
            columns = ", ".join(f"{name} = %({name})s" for name in changes)
            await conn.execute(f"update public.job_openings set {columns} where id = %(id)s", {**changes, "id": opening_id})
        return _opening(await _load_opening(conn, opening_id), settings)


@router.delete("/openings/{opening_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_opening(opening_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("delete from public.job_openings where id = %s returning id", (opening_id,))
        if await cur.fetchone() is None:
            raise _not_found("opening")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- applicants ----------------------------------------------------------------------------------


@router.get("/openings/{opening_id}/applicants")
async def ranking(opening_id: UUID, user: User, pool: Pool) -> list[ApplicantRow]:
    """Best score first; equal scores in the order of the upload. There is no other order."""
    async with user_connection(pool, user.claims) as conn:
        await _load_opening(conn, opening_id)
        cur = await conn.execute(f"select {ROW} from public.applicants where opening_id = %s order by total desc, number", (opening_id,))
        return [ApplicantRow.model_validate(r) for r in await cur.fetchall()]


async def _enqueue(conn: DbConnection, applicant_id: UUID, batch_id: UUID, user_id: UUID) -> None:
    await conn.execute(
        """
        insert into public.applicant_jobs (applicant_id, batch_id, user_id) values (%s, %s, %s)
        on conflict (applicant_id) do update set batch_id = excluded.batch_id, user_id = excluded.user_id, attempts = 0, run_after = now()
        """,
        (applicant_id, batch_id, user_id),
    )


@router.post("/openings/{opening_id}/rescore")
async def rescore(opening_id: UUID, user: User, pool: Pool, engine: Engine, worker: Worker) -> list[ApplicantRow]:
    """The new scores are there at once (rules). The worker then writes the texts again."""
    async with user_connection(pool, user.claims) as conn:
        opening = await _load_opening(conn, opening_id)
    batch_id = uuid4()
    async with service_connection(pool) as conn:
        cur = await conn.execute("select id, lines, portfolio from public.applicants where opening_id = %s order by number for update", (opening_id,))
        for row in await cur.fetchall():
            rating = PortfolioReview.model_validate(row["portfolio"]).rating if row["portfolio"] else None
            result = score(opening, [Line.model_validate(x) for x in row["lines"]], engine.weights, rating)
            await conn.execute("update public.applicants set match = %s, total = %s, scored_at = now(), status = 'processing', error_code = null "
                               "where id = %s", (Jsonb(result.model_dump()), result.total, row["id"]))
            await _enqueue(conn, row["id"], batch_id, user.user_id)
            await conn.execute("select public.log_applicant(%s, 'rescored', %s)", (row["id"], user.user_id))
    worker.wake()
    return await ranking(opening_id, user, pool)


@router.post("/applicants", status_code=status.HTTP_201_CREATED)
async def upload_applicants(
    user: User,
    pool: Pool,
    engine: Engine,
    worker: Worker,
    settings: AppSettings,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    opening_id: Annotated[UUID, Form()],
    consent: Annotated[bool, Form()],
    files: Annotated[list[UploadFile], File()],
    links: Annotated[list[str] | None, Form()] = None,
) -> UploadResult:
    """Each file: parse, remove personal and protected data, score. Only the blinded text is stored; the
    file itself is gone when this request ends. `links`: one entry per file, in the same order."""
    if not consent:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "consent_required", "Confirm that the applicants were informed and agreed.")
    if len(files) > settings.hiring_max_resumes_per_upload:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "too_many_files", f"Upload at most {settings.hiring_max_resumes_per_upload} resumes at once.")
    async with user_connection(pool, user.claims) as conn:
        opening = await _load_opening(conn, opening_id)
    if opening["status"] != "open":
        raise _error(status.HTTP_409_CONFLICT, "opening_closed", "This opening is closed.")
    hour = configured_limits(settings)["hiring_upload_hour"]
    for _ in files:
        await enforce(limiter, [hour], f"user:{user.user_id}", pool=pool, user_id=user.user_id, org_id=opening["org_id"])

    extra = [list(dict.fromkeys(x.split()))[: settings.portfolio_max_links] for x in links or []]
    extra += [[]] * (len(files) - len(extra))
    read = await asyncio.gather(*(_read_resume(f, engine, settings) for f in files))
    batch_id = uuid4()
    result = UploadResult(added=[], rejected=[])
    for item, more in zip(read, extra, strict=False):
        if isinstance(item, RejectedFile):
            result.rejected.append(item)
        else:
            result.added.append(await _store(pool, opening, item[0], item[1], more, engine, batch_id, user, settings))
    worker.wake()
    return result


async def _read_resume(file: UploadFile, engine: CareerEngine, settings: Settings) -> tuple[MaskedResume, int] | RejectedFile:
    name = file.filename or "file"
    data = await file.read()
    if len(data) > settings.career_max_file_mb * MB:
        return RejectedFile(filename=name, message=f"The file is too large (max {settings.career_max_file_mb} MB).")
    if detect_image(data):
        return RejectedFile(filename=name, message="Pictures can't be read: personal data in a picture cannot be removed safely.")
    try:
        doc = await read_file(data, name, engine.parse_limits, settings.parse_max_workers)
        return await prepare_resume(doc, engine.scanner(), blind=True)
    except IngestionError as exc:
        return RejectedFile(filename=name, message=exc.user_message)


async def _store(pool: DbPool, opening: dict[str, Any], resume: MaskedResume, dropped: int, links: list[str], engine: CareerEngine,
                 batch_id: UUID, user: CurrentUser, settings: Settings) -> int:
    result = score(opening, resume.lines, engine.weights)
    who = resume.identity
    links = list(dict.fromkeys([*links, *who.links]))[: settings.portfolio_max_links]
    async with service_connection(pool) as conn:
        cur = await conn.execute("update public.job_openings set applicant_counter = applicant_counter + 1 where id = %s returning applicant_counter",
                                 (opening["id"],))
        row = await cur.fetchone()
        if row is None:
            raise _not_found("opening")
        number: int = row["applicant_counter"]
        cur = await conn.execute(
            """
            insert into public.applicants (org_id, opening_id, number, match, total, lines, removed, has_links, injection_flagged,
                                           consent_confirmed_by, created_by)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id
            """,
            (opening["org_id"], opening["id"], number, Jsonb(result.model_dump()), result.total, Jsonb([x.model_dump() for x in resume.lines]),
             Jsonb(resume.removed), bool(links), dropped > 0, user.user_id, user.user_id),
        )
        new = await cur.fetchone()
        assert new is not None
        await conn.execute("insert into public.applicant_identities (applicant_id, full_name, emails, phones, links) values (%s, %s, %s, %s, %s)",
                           (new["id"], who.name[:100] if who.name else None, who.emails[:5], who.phones[:5], links))
        await _enqueue(conn, new["id"], batch_id, user.user_id)
    return number


async def _open(pool: DbPool, user: CurrentUser, applicant_id: UUID) -> ApplicantOut:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select a.*, o.title as opening_title from public.open_applicant(%s) a join public.job_openings o on o.id = a.opening_id",
            (applicant_id,))
        row = await cur.fetchone()
    if row is None:
        raise _not_found("applicant")
    return ApplicantOut.model_validate(row)


@router.get("/applicants/{applicant_id}")
async def read_applicant(applicant_id: UUID, user: User, pool: Pool) -> ApplicantOut:
    return await _open(pool, user, applicant_id)


@router.post("/applicants/{applicant_id}/identity")
async def reveal_identity(applicant_id: UUID, user: User, pool: Pool) -> IdentityOut:
    """Leaves the blind mode for one applicant, e.g. to invite them. POST: it changes the audit log."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select * from public.reveal_applicant(%s)", (applicant_id,))
        row = await cur.fetchone()
    if row is None:
        raise _not_found("applicant")
    return IdentityOut.model_validate(row)


@router.get("/applicants/{applicant_id}/export")
async def export(
    applicant_id: UUID, user: User, pool: Pool,
    format_: Annotated[Literal["pdf", "docx"], Query(alias="format")] = "pdf", language: Language = "ko",
) -> Response:
    applicant = await _open(pool, user, applicant_id)
    async with service_connection(pool) as conn:  # _open has checked the access
        await conn.execute("select public.log_applicant(%s, 'exported', %s)", (applicant_id, user.user_id))
    data = await asyncio.to_thread(export_applicant, applicant, language, format_)
    return Response(data, media_type=MEDIA[format_], headers={"Content-Disposition": f'attachment; filename="applicant-{applicant.number}.{format_}"'})


@router.delete("/applicants/{applicant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_applicant(applicant_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("delete from public.applicants where id = %s returning id", (applicant_id,))
        if await cur.fetchone() is None:
            raise _not_found("applicant")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- audit log -----------------------------------------------------------------------------------


@router.get("/audit")
async def audit_log(
    user: User, pool: Pool, opening_id: UUID | None = None, limit_: Annotated[int, Query(alias="limit", ge=1, le=500)] = 200
) -> list[AuditEntry]:
    try:
        async with user_connection(pool, user.claims) as conn:
            await require_admin(conn)
            cur = await conn.execute(
                """
                select l.id, l.created_at, l.action, l.actor_id is null as by_system, coalesce(p.full_name, m.email) as actor_name,
                       l.opening_id, l.opening_title, l.applicant_number
                from public.hiring_audit_log l
                left join public.profiles p on p.id = l.actor_id
                left join public.org_member_emails() m on m.user_id = l.actor_id
                where %(opening)s::uuid is null or l.opening_id = %(opening)s
                order by l.id desc limit %(limit)s
                """,
                {"opening": opening_id, "limit": limit_},
            )
            return [AuditEntry.model_validate(r) for r in await cur.fetchall()]
    except psycopg.Error as exc:
        raise_db_error(exc)
