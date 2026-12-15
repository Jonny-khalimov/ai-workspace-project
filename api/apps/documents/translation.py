"""Document translation API (Feature 2). The pipeline itself is the shared core.translation.

GET    /documents/{id}/translations/{lang}/estimate  -> blocks, estimated LLM calls, daily limit
POST   /documents/{id}/translations/{lang}           -> start (202), or the cached result; {"retry": true}
                                                        redoes only failed / flagged blocks
GET    /documents/{id}/translations/{lang}           -> status, progress and translated blocks
GET    /documents/{id}/translations/{lang}/download?format=docx|md
POST   /translations/snippet                         -> a citation snippet in English (hover cards), cached
GET    /glossary?language=en                         -> built-in HR terms + company terms
POST   /glossary  /  DELETE /glossary/{id}           -> admins manage company terms (RLS)

Who can do what: reading the document (RLS on documents: team members for team documents, only
the owner for private ones) is checked AS THE USER first. The translation row itself is written
with the backend's rights, because users must not be able to plant translations (no write grant).
Cache key = (document id, document version = documents.updated_at, target language).
"""

import hashlib
import logging
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from apps.documents.router import _get_document
from apps.documents.schemas import DocumentOut
from apps.meetings.content import build_document
from apps.meetings.store import load_content
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, service_connection, user_connection
from core.ingestion.models import Block, ParsedDocument
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.observability.usage import summarize_usage, usage_scope
from core.rag.citations import snippet
from core.ratelimit import limit
from core.storage import StorageClient, StorageNotFoundError, get_storage
from core.translation.export import to_docx, to_markdown
from core.translation.glossary import HR_GLOSSARY, Glossary
from core.translation.languages import LANGUAGES, TargetLanguage, UnsupportedLanguageError, get_language
from core.translation.models import TranslatedBlock
from core.translation.service import DocumentTranslator, TranslationConfig

logger = logging.getLogger(__name__)
router = APIRouter(tags=["translation"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Storage = Annotated[StorageClient, Depends(get_storage)]
Gateway = Annotated[LLMGateway, Depends(get_llm_gateway)]
AppSettings = Annotated[Settings, Depends(get_settings)]

STALE_MINUTES = 10  # a "running" job without progress for this long is treated as dead (restart)
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class TranslationOut(BaseModel):
    document_id: UUID
    document_version: datetime
    target_language: str
    status: Literal["pending", "running", "done", "partial", "failed"]
    total_blocks: int
    done_blocks: int
    flagged_blocks: int
    estimated_calls: int
    llm_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    model: str | None
    error: str | None
    blocks: list[TranslatedBlock]
    disclaimer: str
    updated_at: datetime


class EstimateOut(BaseModel):
    target_language: str
    blocks: int
    estimated_calls: int
    max_calls: int
    too_large: bool
    cached: bool  # a finished translation of THIS version exists: no LLM calls needed
    status: str | None  # of the existing translation of this version, if any
    daily_limit: int
    used_today: int


class StartRequest(BaseModel):
    retry: bool = False  # redo failed and flagged blocks of an existing translation


class SnippetRequest(BaseModel):
    chunk_id: UUID
    target_language: str = Field(default="en", pattern=r"^[a-z]{2}$")


class SnippetOut(BaseModel):
    chunk_id: UUID
    source: str
    translation: str
    cached: bool


class GlossaryTermOut(BaseModel):
    id: UUID | None  # None = built-in term (can't be deleted)
    source_term: str
    target_term: str
    company: bool


class GlossaryOut(BaseModel):
    target_language: str
    terms: list[GlossaryTermOut]


class GlossaryCreate(BaseModel):
    target_language: str = Field(default="en", pattern=r"^[a-z]{2}$")
    source_term: str = Field(min_length=1, max_length=50)
    target_term: str = Field(min_length=1, max_length=100)


# ---- helpers ---------------------------------------------------------------------------------


def language_or_422(code: str) -> TargetLanguage:
    try:
        return get_language(code)
    except UnsupportedLanguageError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


async def company_terms(pool: DbPool, user: CurrentUser, language: str) -> dict[str, str]:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select source_term, target_term from public.glossary_terms where target_language = %s", (language,)
        )
        return {r["source_term"]: r["target_term"] for r in await cur.fetchall()}


def make_translator(gateway: LLMGateway, language: TargetLanguage, glossary: Glossary, s: Settings) -> DocumentTranslator:
    return DocumentTranslator(gateway, language, glossary, TranslationConfig(
        budget_ratio=s.translation_budget_ratio,
        max_items_per_batch=s.translation_max_items_per_batch,
        max_output_tokens=s.translation_max_output_tokens,
    ))


async def readable_document(pool: DbPool, user: CurrentUser, storage: StorageClient, document_id: UUID
                            ) -> tuple[DocumentOut, ParsedDocument]:
    """The document (404 if not visible to the user, 409 if not ready) and its parsed blocks."""
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
        cur = await conn.execute("select parsed_path from public.documents where id = %s", (document_id,))
        row = await cur.fetchone()
        # A meeting has no file: its minutes, as they are now, are the document.
        meeting = await load_content(conn, document.meeting_id) if document.meeting_id else None
    if meeting is not None and document.status == "ready":
        return document, build_document(meeting)
    parsed_path = row["parsed_path"] if row else None
    if document.status != "ready" or not parsed_path:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The document is not ready (status: {document.status}).")
    try:
        data = await storage.download(parsed_path, access_token=user.access_token)
    except StorageNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Extracted text not found. Try 'Reprocess'.") from exc
    return document, ParsedDocument.model_validate_json(data)


async def read_translation(pool: DbPool, user: CurrentUser, document: DocumentOut, language: str) -> dict[str, Any] | None:
    """The translation of the CURRENT document version (as the user: RLS on the row too)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select * from public.document_translations "
            "where document_id = %s and document_version = %s and target_language = %s",
            (document.id, document.updated_at, language),
        )
        return await cur.fetchone()


def to_out(row: dict[str, Any], language: TargetLanguage) -> TranslationOut:
    return TranslationOut(
        **{k: row[k] for k in ("document_id", "document_version", "target_language", "status", "total_blocks",
                               "done_blocks", "flagged_blocks", "estimated_calls", "llm_calls", "tokens_in",
                               "tokens_out", "model", "error", "updated_at")},
        cost_usd=float(row["cost_usd"] or 0),
        blocks=[TranslatedBlock.model_validate(b) for b in row["blocks"] or []],
        disclaimer=language.disclaimer,
    )


async def used_today(pool: DbPool, user_id: UUID) -> int:
    """New translations this user started today (Korean calendar day). Retries don't count."""
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            """
            select count(*) as n from public.document_translations
            where created_by = %s
              and created_at >= (date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul')
            """,
            (user_id,),
        )
        row = await cur.fetchone()
    return int(row["n"]) if row else 0


# ---- the background job ------------------------------------------------------------------------


async def run_translation(
    translation_id: UUID,
    document: DocumentOut,
    parsed: ParsedDocument,
    translator: DocumentTranslator,
    pool: DbPool,
    user_id: UUID,
    kept: list[TranslatedBlock],
    only_orders: set[int] | None,
) -> None:
    """Translate batch by batch, saving progress after each batch (the UI polls the row).
    Every LLM call lands in llm_calls (task "translate", this document and user)."""
    blocks = {b.order: b for b in kept}
    team_id = None if document.private else document.team_id

    async def save(status_: str, error: str | None = None, usage: Any = None) -> None:
        values = sorted(blocks.values(), key=lambda b: b.order)
        totals = summarize_usage(usage.calls) if usage is not None else None
        async with service_connection(pool) as conn:
            await conn.execute(
                """
                update public.document_translations
                set status = %s, blocks = %s, done_blocks = %s, flagged_blocks = %s, error = %s,
                    llm_calls = llm_calls + coalesce(%s, 0), tokens_in = tokens_in + coalesce(%s, 0),
                    tokens_out = tokens_out + coalesce(%s, 0), cost_usd = cost_usd + coalesce(%s, 0),
                    model = coalesce(%s, model)
                where id = %s
                """,
                (
                    status_, Jsonb([b.model_dump(mode="json") for b in values]),
                    sum(b.status != "failed" for b in values), sum(b.status == "flagged" for b in values),
                    error[:500] if error else None,
                    totals.calls if totals else None, totals.tokens_in if totals else None,
                    totals.tokens_out if totals else None, Decimal(str(round(totals.cost_usd, 8))) if totals else None,
                    next((c.model for c in reversed(usage.calls) if c.status == "ok"), None) if usage else None,
                    translation_id,
                ),
            )

    async def progress(finished: list[TranslatedBlock]) -> None:
        blocks.update({b.order: b for b in finished})
        await save("running")

    with usage_scope(org_id=document.org_id, team_id=team_id, user_id=user_id, document_id=document.id) as usage:
        try:
            await translator.translate(parsed, only_orders=only_orders, on_progress=progress)
            total = len([b for b in parsed.blocks if b.text.strip()])
            failed = sum(b.status == "failed" for b in blocks.values()) + max(0, total - len(blocks))
            final = "done" if failed == 0 else ("failed" if failed >= total else "partial")
            await save(final, "Some blocks could not be translated. Press Retry." if failed else None, usage)
            logger.info("translation_finished id=%s status=%s calls=%d", translation_id, final, len(usage.calls))
        except Exception as err:  # noqa: BLE001  (the row must never stay "running")
            logger.exception("translation_failed id=%s", translation_id)
            await save("failed", f"{type(err).__name__}: {str(err)[:300]}", usage)


# ---- endpoints ---------------------------------------------------------------------------------


@router.get("/documents/{document_id}/translations/{language}/estimate")
async def estimate_translation(
    document_id: UUID, language: str, user: User, pool: Pool, storage: Storage, gateway: Gateway, settings: AppSettings
) -> EstimateOut:
    lang = language_or_422(language)
    document, parsed = await readable_document(pool, user, storage, document_id)
    existing = await read_translation(pool, user, document, lang.code)
    translator = make_translator(gateway, lang, Glossary.for_language(lang.code, await company_terms(pool, user, lang.code)),
                                 settings)
    calls = translator.estimate_calls(parsed)
    return EstimateOut(
        target_language=lang.code, blocks=len([b for b in parsed.blocks if b.text.strip()]), estimated_calls=calls,
        max_calls=settings.translation_max_calls, too_large=calls > settings.translation_max_calls,
        cached=bool(existing and existing["status"] == "done"), status=existing["status"] if existing else None,
        daily_limit=settings.translation_daily_limit, used_today=await used_today(pool, user.user_id),
    )


@router.get("/documents/{document_id}/translations/{language}")
async def get_translation(document_id: UUID, language: str, user: User, pool: Pool) -> TranslationOut:
    lang = language_or_422(language)
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
    row = await read_translation(pool, user, document, lang.code)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No translation of this document version yet.")
    return to_out(row, lang)


@router.post("/documents/{document_id}/translations/{language}", status_code=status.HTTP_202_ACCEPTED)
async def start_translation(
    document_id: UUID,
    language: str,
    background: BackgroundTasks,
    user: User,
    pool: Pool,
    storage: Storage,
    gateway: Gateway,
    settings: AppSettings,
    response: Response,
    body: StartRequest | None = None,
) -> TranslationOut:
    lang = language_or_422(language)
    retry = bool(body and body.retry)
    document, parsed = await readable_document(pool, user, storage, document_id)
    existing = await read_translation(pool, user, document, lang.code)
    if existing is not None and existing["status"] == "done" and not retry:
        response.status_code = status.HTTP_200_OK  # cached: nothing to do
        return to_out(existing, lang)

    glossary = Glossary.for_language(lang.code, await company_terms(pool, user, lang.code))
    translator = make_translator(gateway, lang, glossary, settings)
    kept: list[TranslatedBlock] = []
    only_orders: set[int] | None = None
    if existing is not None:  # resume / retry: keep the good blocks, redo failed + flagged + missing
        previous = [TranslatedBlock.model_validate(b) for b in existing["blocks"] or []]
        kept = [b for b in previous if b.status == "done"]
        only_orders = {b.order for b in parsed.blocks if b.text.strip()} - {b.order for b in kept}
        if not only_orders:
            response.status_code = status.HTTP_200_OK
            return to_out(existing, lang)
    else:
        if await used_today(pool, user.user_id) >= settings.translation_daily_limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, {
                "code": "translation_daily_limit",
                "message": f"You can start {settings.translation_daily_limit} new translations per day. "
                           "Please try again tomorrow.",
            })
    calls = translator.estimate_calls(parsed, only_orders)
    if calls > settings.translation_max_calls:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {
            "code": "translation_too_large",
            "message": f"This document needs about {calls} AI calls (limit {settings.translation_max_calls}).",
        })

    total = len([b for b in parsed.blocks if b.text.strip()])
    try:
        async with service_connection(pool) as conn:
            # Atomic claim: one job per (document version, language) at a time.
            cur = await conn.execute(
                """
                insert into public.document_translations as t
                    (document_id, document_version, target_language, org_id, status, total_blocks,
                     estimated_calls, created_by)
                values (%(doc)s, %(version)s, %(lang)s, %(org)s, 'running', %(total)s, %(calls)s, %(user)s)
                on conflict (document_id, document_version, target_language) do update
                    set status = 'running', error = null, total_blocks = excluded.total_blocks,
                        estimated_calls = excluded.estimated_calls
                    where t.status <> 'running' or t.updated_at < now() - make_interval(mins => %(stale)s)
                returning id
                """,
                {"doc": document.id, "version": document.updated_at, "lang": lang.code, "org": document.org_id,
                 "total": total, "calls": calls, "user": user.user_id, "stale": STALE_MINUTES},
            )
            claimed = await cur.fetchone()
    except pg_errors.ForeignKeyViolation as exc:  # the document was deleted meanwhile
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found") from exc
    if claimed is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This document is already being translated.")

    background.add_task(run_translation, claimed["id"], document, parsed, translator, pool, user.user_id, kept,
                        only_orders)
    row = await read_translation(pool, user, document, lang.code)
    assert row is not None
    return to_out(row, lang)


@router.get("/documents/{document_id}/translations/{language}/download")
async def download_translation(
    document_id: UUID,
    language: str,
    user: User,
    pool: Pool,
    file_format: Annotated[Literal["docx", "md"], Query(alias="format")] = "docx",
) -> Response:
    lang = language_or_422(language)
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
    row = await read_translation(pool, user, document, lang.code)
    if row is None or row["status"] not in ("done", "partial"):
        raise HTTPException(status.HTTP_409_CONFLICT, "The translation is not finished yet.")
    blocks = [TranslatedBlock.model_validate(b) for b in row["blocks"] or []]
    name = f"{document.title} ({lang.name})"
    if file_format == "md":
        content, media = to_markdown(document.title, blocks, lang).encode("utf-8"), "text/markdown; charset=utf-8"
    else:
        content, media = to_docx(document.title, blocks, lang), DOCX_MIME
    filename = f"{name}.{file_format}"
    # RFC 5987: Korean file names need the UTF-8 form; the ASCII fallback keeps old clients happy.
    disposition = f"attachment; filename=\"translation.{file_format}\"; filename*=UTF-8''{quote(filename)}"
    return Response(content=content, media_type=media, headers={"Content-Disposition": disposition})


@router.post("/translations/snippet", dependencies=[Depends(limit("search_minute"))])
async def translate_snippet(body: SnippetRequest, user: User, pool: Pool, gateway: Gateway, settings: AppSettings
                            ) -> SnippetOut:
    """The citation hover card in English mode: the Korean snippet of a chunk the user can read,
    translated once and cached (key: chunk, language, hash of the snippet text)."""
    lang = language_or_422(body.target_language)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select content from public.chunks where id = %s", (body.chunk_id,))
        row = await cur.fetchone()
    if row is None:  # missing or not readable (RLS): same answer
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Source not found.")
    source = snippet(row["content"])
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select translation from public.translation_snippets "
            "where chunk_id = %s and target_language = %s and content_hash = %s",
            (body.chunk_id, lang.code, digest),
        )
        cached = await cur.fetchone()
    if cached is not None:
        return SnippetOut(chunk_id=body.chunk_id, source=source, translation=cached["translation"], cached=True)

    translator = make_translator(gateway, lang, Glossary.for_language(lang.code, await company_terms(pool, user, lang.code)),
                                 settings)
    one = ParsedDocument(title="", file_type="docx", blocks=[Block(type="paragraph", text=source, order=0)])
    with usage_scope(user_id=user.user_id):
        blocks = await translator.translate(one)
    if not blocks or blocks[0].status == "failed":
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The AI models are busy. Please try again.")
    translation = blocks[0].text
    async with service_connection(pool) as conn:
        await conn.execute(
            "insert into public.translation_snippets (chunk_id, target_language, content_hash, translation) "
            "values (%s, %s, %s, %s) on conflict do nothing",
            (body.chunk_id, lang.code, digest, translation),
        )
    return SnippetOut(chunk_id=body.chunk_id, source=source, translation=translation, cached=False)


# ---- glossary --------------------------------------------------------------------------------


@router.get("/glossary")
async def list_glossary(user: User, pool: Pool, language: Annotated[str, Query()] = "en") -> GlossaryOut:
    lang = language_or_422(language)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select id, source_term, target_term from public.glossary_terms where target_language = %s "
            "order by source_term", (lang.code,),
        )
        company = await cur.fetchall()
    overridden = {r["source_term"] for r in company}
    terms = [GlossaryTermOut(id=r["id"], source_term=r["source_term"], target_term=r["target_term"], company=True)
             for r in company]
    terms += [GlossaryTermOut(id=None, source_term=s, target_term=t, company=False)
              for s, t in sorted(HR_GLOSSARY.get(lang.code, {}).items()) if s not in overridden]
    return GlossaryOut(target_language=lang.code, terms=terms)


@router.post("/glossary", status_code=status.HTTP_201_CREATED)
async def add_glossary_term(body: GlossaryCreate, user: User, pool: Pool) -> GlossaryTermOut:
    """Admins only (RLS: the insert policy checks is_org_admin())."""
    if body.target_language not in LANGUAGES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unsupported target language.")
    source, target = " ".join(body.source_term.split()), " ".join(body.target_term.split())
    try:
        async with user_connection(pool, user.claims) as conn:
            cur = await conn.execute(
                "insert into public.glossary_terms (org_id, target_language, source_term, target_term) "
                "values (public.current_org_id(), %s, %s, %s) returning id",
                (body.target_language, source, target),
            )
            row = await cur.fetchone()
    except pg_errors.InsufficientPrivilege as exc:  # RLS refused: not an admin
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can add glossary terms.") from exc
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"'{source}' is already in the glossary.") from exc
    assert row is not None
    return GlossaryTermOut(id=row["id"], source_term=source, target_term=target, company=True)


@router.delete("/glossary/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_glossary_term(term_id: UUID, user: User, pool: Pool) -> Response:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("delete from public.glossary_terms where id = %s returning id", (term_id,))
        row = await cur.fetchone()
    if row is None:  # not found, another company's, or not an admin (RLS)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Term not found (only admins can delete terms).")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
