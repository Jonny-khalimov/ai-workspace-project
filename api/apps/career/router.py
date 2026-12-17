"""Public API of the career page. No login needed.

POST /career/analyze   resume, 자기소개서, portfolio and posting -> the signed report
POST /career/ask       a question about a signed report
POST /career/export    a signed report -> PDF or DOCX

Nothing is stored: the files live in the memory of one request, the report lives in the visitor's
browser (signed, see core/security/signing.py). A logged-in user may SAVE the PDF: the browser then
uploads it to POST /documents as a private document, with that endpoint's own checks and RLS.
"""

import asyncio
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import ValidationError

from apps.career.ask import ask
from apps.career.export import export_report
from apps.career.schemas import AskRequest, AskResponse, SignedReport
from apps.career.service import CareerInput, CareerService, PostingUnreadableError, Upload, split_links
from core.auth import CurrentUser, get_optional_user
from core.career.schemas import Language
from core.export.report import MEDIA
from core.ingestion.errors import IngestionError
from core.llm.errors import LLMError
from core.ratelimit import RateLimiter, get_rate_limiter
from core.security.events import record_security_event
from core.security.public_page import PageGuard
from core.security.signing import SignatureInvalidError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/career", tags=["career"])
MAX_REPORT_CHARS = 800_000


def get_career_service(request: Request) -> CareerService:
    service: CareerService = request.app.state.career
    return service


Service = Annotated[CareerService, Depends(get_career_service)]


def get_guard(request: Request, service: Service, limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
              user: Annotated[CurrentUser | None, Depends(get_optional_user)]) -> PageGuard:
    return PageGuard("career", request, service.settings, service.events, limiter, user)


Guarded = Annotated[PageGuard, Depends(get_guard)]


def _error(code: int, name: str, message: str) -> HTTPException:
    return HTTPException(code, {"code": name, "message": message})


def _busy() -> HTTPException:
    return _error(503, "career_ai_busy", "The AI service is busy. Please try again in a few minutes.")


async def _read(file: UploadFile | None) -> Upload | None:
    # An empty file field of a browser form arrives as a file without a name.
    return Upload(await file.read(), file.filename) if file and file.filename else None


@router.post("/analyze")
async def analyze(
    service: Service,
    guard: Guarded,
    consent: Annotated[bool, Form()],
    turnstile_token: Annotated[str, Form(max_length=2048)],
    resume: Annotated[UploadFile, File()],
    letter: Annotated[UploadFile | None, File()] = None,
    letter_text: Annotated[str, Form()] = "",
    posting: Annotated[list[UploadFile] | None, File()] = None,
    posting_text: Annotated[str, Form()] = "",
    links: Annotated[str, Form(max_length=3000)] = "",
    portfolio: Annotated[UploadFile | None, File()] = None,
) -> SignedReport:
    if not consent:
        raise _error(422, "consent_required", "Please agree to the data processing first.")
    if service.verifier is None:
        raise _error(503, "career_not_configured", "The career assistant is not configured.")
    await guard.hit("career_attempt_minute", guard.ip)

    main = await _read(resume)
    if main is None:
        raise _error(422, "invalid_file", "Please upload your resume.")
    data = CareerInput(resume=main, letter_file=await _read(letter), letter_text=letter_text, posting_text=posting_text, links=split_links(links),
                       posting_files=[u for f in posting or [] if (u := await _read(f))], portfolio_pdf=await _read(portfolio))
    try:
        service.check_input(data)
        await guard.check_person(service.verifier, turnstile_token)
        parsed = await service.parse(data)
    except IngestionError as exc:
        raise _error(422, "invalid_file", exc.user_message) from exc
    await guard.hit_daily("career")  # last: only a real analysis counts

    started, outcome = time.monotonic(), "error"
    try:
        signed = await service.report(data, parsed)
        outcome = "ok"
    except PostingUnreadableError as exc:
        raise _error(422, "not_a_posting", "We found no requirements in the job posting.") from exc
    except IngestionError as exc:
        raise _error(422, "invalid_file", exc.user_message) from exc
    except LLMError as exc:
        logger.warning("career_analyze_failed error=%s", type(exc).__name__)
        raise _busy() from exc
    finally:
        await service.events.record("analysis", "", outcome, int((time.monotonic() - started) * 1000))
    if signed.report.injection_flagged:
        await service.events.record("injection_flagged")
        await record_security_event(service.events.pool, "injection_flagged", details={"page": "career"})
    return signed


def _verify(service: CareerService, signed: SignedReport) -> None:
    try:
        service.signer.check_report(signed.report, signed.signature)
    except SignatureInvalidError as exc:
        raise _error(410, "career_session_expired", "This report has expired. Please start again.") from exc


@router.post("/ask")
async def ask_about_report(body: AskRequest, service: Service, guard: Guarded) -> AskResponse:
    _verify(service, body)
    await guard.hit_daily("career_ask")
    outcome = "error"
    try:
        answer = await ask(service.gateway, body.report, body.question, body.language, body.history)
        outcome = "ok"
        return answer
    except LLMError as exc:
        logger.warning("career_ask_failed error=%s", type(exc).__name__)
        raise _busy() from exc
    finally:
        await service.events.record("question", "", outcome)


@router.post("/export")
async def export(
    service: Service,
    guard: Guarded,
    signed: Annotated[str, Form(max_length=MAX_REPORT_CHARS)],
    format_: Annotated[Literal["pdf", "docx"], Form(alias="format")] = "pdf",
    language: Annotated[Language, Form()] = "ko",
) -> Response:
    try:
        body = SignedReport.model_validate_json(signed)
    except ValidationError as exc:
        raise _error(422, "invalid_report", "This report is not valid.") from exc
    _verify(service, body)
    await guard.hit("career_export_hour", guard.ip)
    data = await asyncio.to_thread(export_report, body.report, language, format_)
    await service.events.record("export", format_)
    name = f"career-report-{body.report.created_at:%Y%m%d}.{format_}"
    return Response(data, media_type=MEDIA[format_], headers={"Content-Disposition": f'attachment; filename="{name}"'})
