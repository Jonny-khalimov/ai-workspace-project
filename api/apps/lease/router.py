"""Public API of the lease checker. No login needed.

POST /lease/extract   the redacted pages (JPEG/PNG) -> the facts, for the user to check and edit
POST /lease/check     the confirmed facts -> the signed report
POST /lease/ask       a question about a signed report
POST /lease/export    a signed report -> PDF or DOCX

Nothing is stored. The pages live in the memory of one request, the facts and the report live in
the visitor's browser (signed, see signing.py). A logged-in user may SAVE the PDF: the browser then
uploads it to POST /documents as a private document, with that endpoint's own checks and RLS.

A login only gives higher limits here. It is NOT written to llm_calls or security_events: an
employer's admin must not see that an employee has checked a lease.
"""

import asyncio
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from pydantic import ValidationError

from apps.lease.ask import ask
from apps.lease.export import report_docx, report_pdf
from apps.lease.extraction import NotALeaseError
from apps.lease.schemas import AskRequest, AskResponse, CheckRequest, ExtractResponse, Language, SignedReport
from apps.lease.service import LeaseService
from core.auth import CurrentUser, get_optional_user
from core.export.report import MEDIA
from core.ingestion.errors import IngestionError
from core.llm.errors import LLMError
from core.ratelimit import RateLimiter, get_rate_limiter
from core.security.events import record_security_event
from core.security.public_page import PageGuard
from core.security.signing import SignatureInvalidError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/lease", tags=["lease"])

MAX_REPORT_CHARS = 300_000


def get_lease_service(request: Request) -> LeaseService:
    service: LeaseService = request.app.state.lease
    return service


Service = Annotated[LeaseService, Depends(get_lease_service)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]
OptionalUser = Annotated[CurrentUser | None, Depends(get_optional_user)]


def _error(code: int, name: str, message: str) -> HTTPException:
    return HTTPException(code, {"code": name, "message": message})


def _expired() -> HTTPException:
    return _error(status.HTTP_410_GONE, "lease_session_expired", "This analysis has expired. Please upload the contract again.")


def _busy() -> HTTPException:
    return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "lease_ai_busy", "The AI service is busy. Please try again in a few minutes.")


def get_guard(request: Request, service: Service, limiter: Limiter, user: OptionalUser) -> PageGuard:
    return PageGuard("lease", request, service.settings, service.events, limiter, user)


Guarded = Annotated[PageGuard, Depends(get_guard)]


@router.post("/extract")
async def extract_contract(
    service: Service,
    guard: Guarded,
    consent: Annotated[bool, Form()],
    turnstile_token: Annotated[str, Form(max_length=2048)],
    pages: Annotated[list[UploadFile], File()],
    registry: Annotated[list[UploadFile] | None, File()] = None,
) -> ExtractResponse:
    if not consent:
        raise _error(422, "consent_required", "Please agree to the data processing first.")
    if service.verifier is None:
        raise _error(503, "lease_not_configured", "The lease checker is not configured.")
    await guard.hit("lease_attempt_minute", guard.ip)

    contract_pages = [await f.read() for f in pages]
    registry_pages = [await f.read() for f in registry or []]
    try:
        service.check_pages(contract_pages, registry_pages)
    except IngestionError as exc:
        raise _error(422, "invalid_file", exc.user_message) from exc

    await guard.check_person(service.verifier, turnstile_token)
    await guard.hit_daily("lease")  # last: only a real analysis counts

    started = time.monotonic()
    outcome = "error"
    try:
        found = await service.extract(contract_pages, registry_pages)
        outcome = "ok"
    except NotALeaseError as exc:
        raise _error(422, f"not_a_{exc}", "This does not look like the right document.") from exc
    except IngestionError as exc:
        raise _error(422, "invalid_file", exc.user_message) from exc
    except LLMError as exc:
        logger.warning("lease_extract_failed error=%s", type(exc).__name__)
        raise _busy() from exc
    finally:
        await service.events.record("analysis", "", outcome, int((time.monotonic() - started) * 1000))

    if found.injection_flagged:
        await service.events.record("injection_flagged")
        await record_security_event(service.events.pool, "injection_flagged", details={
            "page": "lease", "clauses": sum(c.flagged for c in found.contract.clauses)})
    return ExtractResponse(
        session=service.signer.new_session(), contract=found.contract, contract_meta=found.contract_meta,
        registry=found.registry, registry_meta=found.registry_meta, needs_review=found.needs_review,
        injection_flagged=found.injection_flagged,
    )


@router.post("/check")
async def check_contract(body: CheckRequest, service: Service, guard: Guarded) -> SignedReport:
    try:
        session = service.signer.read_session(body.session)
    except SignatureInvalidError as exc:
        raise _expired() from exc
    await guard.hit("lease_session_checks", f"session:{session}")
    started = time.monotonic()
    result = await service.report(body)
    await service.events.record("check", "", "ok", int((time.monotonic() - started) * 1000))
    return result


def _verify(service: LeaseService, signed: SignedReport) -> None:
    try:
        service.signer.check_report(signed.report, signed.signature)
    except SignatureInvalidError as exc:
        raise _expired() from exc


@router.post("/ask")
async def ask_about_contract(body: AskRequest, service: Service, guard: Guarded) -> AskResponse:
    _verify(service, body)
    await guard.hit_daily("lease_ask")
    outcome = "error"
    try:
        answer = await ask(service.gateway, body.report, body.question, body.language, body.history)
        outcome = "ok"
        return answer
    except LLMError as exc:
        logger.warning("lease_ask_failed error=%s", type(exc).__name__)
        raise _busy() from exc
    finally:
        await service.events.record("question", "", outcome)


@router.post("/export")
async def export_report(
    service: Service,
    guard: Guarded,
    signed: Annotated[str, Form(max_length=MAX_REPORT_CHARS)],
    format_: Annotated[Literal["pdf", "docx"], Form(alias="format")] = "pdf",
    language: Annotated[Language, Form()] = "ko",
    pages: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    """`pages` (PDF only): the redacted pages again, so that a logged-in user can save one file with
    the report AND the contract. The server does not have them any more."""
    try:
        body = SignedReport.model_validate_json(signed)
    except ValidationError as exc:
        raise _error(422, "invalid_report", "This report is not valid.") from exc
    _verify(service, body)
    await guard.hit("lease_export_hour", guard.ip)
    if format_ == "docx":
        data = await asyncio.to_thread(report_docx, body.report, language)
    else:
        images = [await f.read() for f in pages or []]
        try:
            if images:
                service.check_pages(images, [])
                images = await service.clean(images)
        except IngestionError as exc:
            raise _error(422, "invalid_file", exc.user_message) from exc
        data = await asyncio.to_thread(report_pdf, body.report, language, images)
    await service.events.record("export", format_)
    name = f"lease-report-{body.report.created_at:%Y%m%d}.{format_}"
    return Response(data, media_type=MEDIA[format_], headers={"Content-Disposition": f'attachment; filename="{name}"'})
