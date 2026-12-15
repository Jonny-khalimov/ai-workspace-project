"""Document endpoints. Every database query runs AS THE USER (RLS), and every
Storage call sends the user's token (Storage RLS)."""

import logging
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from psycopg import errors as pg_errors

from app.config import Settings, get_settings
from apps.documents.embedding import embed_document
from apps.documents.files import display_title, normalize_filename, safe_storage_name, sha256_hex, storage_folder
from apps.documents.injection_scan import scan_document
from apps.documents.processing import ProcessingOptions, guard_config, process_document
from apps.documents.schemas import (
    DOCUMENT_COLUMNS,
    DOCUMENT_FROM,
    BulkDeleteRequest,
    BulkDeleteResult,
    ChunkOut,
    DocumentOut,
    DocumentPage,
    FileUrlOut,
    SuggestionsOut,
)
from apps.documents.suggestions import suggest_questions
from apps.meetings.content import build_document
from apps.meetings.store import load_content
from core.auth import CurrentUser, get_current_user
from core.db import DbConnection, DbPool, get_pool, user_connection
from core.ingestion.detect import check_file
from core.ingestion.errors import IngestionError, UnsupportedFileError
from core.ingestion.safety import ZIP_TYPES, ParseLimits, check_zip
from core.ingestion.models import MIME_TYPES, ParsedDocument
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.ratelimit import limit
from core.storage import StorageClient, StorageError, StorageNotFoundError, get_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["documents"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Storage = Annotated[StorageClient, Depends(get_storage)]
Gateway = Annotated[LLMGateway, Depends(get_llm_gateway)]

READ_CHUNK = 1024 * 1024
# An embedding run that has not saved progress for this long is treated as dead (e.g. server restart).
EMBEDDING_STALE_MINUTES = 5


async def _get_document(conn: DbConnection, document_id: UUID) -> DocumentOut:
    cur = await conn.execute(f"select {DOCUMENT_COLUMNS} from {DOCUMENT_FROM} where d.id = %s", (document_id,))
    row = await cur.fetchone()
    if row is None:  # does not exist OR RLS hides it: same answer, so nothing leaks
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return DocumentOut.from_row(row)


async def _get_file_document(conn: DbConnection, document_id: UUID) -> DocumentOut:
    """For actions on uploaded files. A meeting's index entry is managed by /meetings."""
    document = await _get_document(conn, document_id)
    if document.meeting_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This belongs to a meeting. Use the meeting page.")
    return document


async def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read the upload, stopping as soon as it is over the limit."""
    too_big = HTTPException(
        status.HTTP_413_CONTENT_TOO_LARGE, f"File is too big. The limit is {max_bytes // (1024 * 1024)} MB."
    )
    if file.size is not None and file.size > max_bytes:
        raise too_big
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise too_big
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(limit("upload_hour"))])
async def upload_document(
    request: Request,
    background: BackgroundTasks,
    user: User,
    pool: Pool,
    storage: Storage,
    gateway: Gateway,
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File()],
    team_id: Annotated[UUID, Form()],
    # Feature 2: "private" = My documents (only I can see it, never in team search). team_id is
    # still required: it anchors the row to one of my teams (foreign keys), nothing more.
    visibility: Annotated[Literal["team", "private"], Form()] = "team",
) -> DocumentOut:
    # 0. One file per request (a form with several "file" fields is refused, not silently cut).
    form = await request.form()
    if len(form.getlist("file")) > settings.max_files_per_upload:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Upload at most {settings.max_files_per_upload} file(s) per request.",
        )

    # 1. The user must be a member of the team (this also gives us the org id).
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select t.org_id from public.teams t
            join public.team_members tm on tm.team_id = t.id
            where t.id = %s and tm.user_id = auth.uid()
            """,
            (team_id,),
        )
        team = await cur.fetchone()
    if team is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of this team.")
    org_id: UUID = team["org_id"]

    # 2. Size, name and REAL type (from the bytes, not the extension).
    data = await _read_limited(file, settings.max_upload_mb * 1024 * 1024)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The file is empty.")
    filename = normalize_filename(file.filename or "")
    try:
        file_type = check_file(data, filename)
        if file_type in ZIP_TYPES:
            # Zip-bomb limits on the table of contents only: refused BEFORE anything is stored.
            # (PDF limits and everything else are checked in the isolated parser process.)
            check_zip(data, ParseLimits.from_settings(settings))
    except UnsupportedFileError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, exc.user_message) from exc
    except IngestionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.user_message) from exc
    checksum = sha256_hex(data)

    # 3. Duplicate? Same bytes already in this team (or in my private documents) -> 409.
    private = visibility == "private"
    owner_id = user.user_id if private else None
    document_id = uuid4()
    folder = storage_folder(org_id, team_id, document_id, owner_id)
    file_path = f"{folder}/{safe_storage_name(filename, file_type)}"
    try:
        async with user_connection(pool, user.claims) as conn:
            existing = await _existing_copy(conn, team_id, checksum, private)
            if existing is None:
                await conn.execute(
                    """
                    insert into public.documents
                      (id, org_id, team_id, title, file_path, file_type, file_size, mime_type, checksum,
                       status, processing_stage, uploaded_by, owner_id)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'uploading', 'uploading', auth.uid(), %s)
                    """,
                    (document_id, org_id, team_id, display_title(filename), file_path, file_type,
                     len(data), MIME_TYPES[file_type], checksum, owner_id),
                )
    except pg_errors.UniqueViolation:  # the same file uploaded twice at the same moment
        existing = await _find_by_checksum(pool, user, team_id, checksum, private)
    if existing is not None:
        where = "your private documents" if private else "this team"
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "message": f"This file is already in {where} as '{existing['title']}'.",
                "document_id": str(existing["id"]),
            },
        )

    # 4. Store the file (as the user), then hand off to background processing.
    try:
        await storage.upload(file_path, data, content_type=MIME_TYPES[file_type], access_token=user.access_token)
    except StorageError as exc:
        logger.error("upload_storage_failed id=%s status=%s", document_id, exc.status_code)
        async with user_connection(pool, user.claims) as conn:
            await conn.execute("delete from public.documents where id = %s", (document_id,))
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not store the file. Please try again.") from exc

    async with user_connection(pool, user.claims) as conn:
        await conn.execute(
            "update public.documents set status = 'processing', processing_stage = null, updated_at = now() where id = %s",
            (document_id,),
        )
        document = await _get_document(conn, document_id)
    background.add_task(
        process_document, document_id, user, pool, storage, gateway, ProcessingOptions.from_settings(settings)
    )
    return document


async def _existing_copy(conn: DbConnection, team_id: UUID, checksum: str, private: bool) -> dict[str, object] | None:
    """The same file already uploaded: in this team (team upload) or in MY private documents."""
    if private:
        cur = await conn.execute(
            "select id, title from public.documents where owner_id = auth.uid() and checksum = %s", (checksum,)
        )
    else:
        cur = await conn.execute(
            "select id, title from public.documents where team_id = %s and checksum = %s and owner_id is null",
            (team_id, checksum),
        )
    return await cur.fetchone()


async def _find_by_checksum(
    pool: DbPool, user: CurrentUser, team_id: UUID, checksum: str, private: bool = False
) -> dict[str, object] | None:
    async with user_connection(pool, user.claims) as conn:
        return await _existing_copy(conn, team_id, checksum, private)


# Sort keys the client may ask for -> SQL. A whitelist: user input never becomes SQL text.
SORT_COLUMNS = {"created_at": "d.created_at", "title": "d.title", "file_size": "d.file_size"}
# "processing" in the UI = still uploading OR processing.
STATUS_FILTER = {"ready": ["ready"], "processing": ["uploading", "processing"], "failed": ["failed"]}


@router.get("")
async def list_documents(
    user: User,
    pool: Pool,
    settings: Annotated[Settings, Depends(get_settings)],
    team_id: Annotated[UUID | None, Query()] = None,  # omitted = all of the user's teams
    q: Annotated[str | None, Query(max_length=200)] = None,  # part of the title
    file_type: Annotated[Literal["pdf", "docx", "xlsx", "hwp", "hwpx"] | None, Query()] = None,
    doc_status: Annotated[Literal["ready", "processing", "failed"] | None, Query(alias="status")] = None,
    sort: Annotated[Literal["created_at", "title", "file_size"], Query()] = "created_at",
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1)] = 20,
    # Feature 2: "team" = team documents (default), "private" = only MY private documents.
    scope: Annotated[Literal["team", "private"], Query()] = "team",
) -> DocumentPage:
    """One page of documents (server-side filter, sort and pagination). RLS limits the rows to
    the user's teams (and the user's own private documents), so "all teams" needs no extra
    filter; `scope` picks team documents OR my private ones, never a mix."""
    page_size = min(page_size, settings.documents_page_size_max)
    pattern = f"%{escape_like(q.strip())}%" if q and q.strip() else None
    direction = "asc" if order == "asc" else "desc"
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            f"""
            select {DOCUMENT_COLUMNS}, count(*) over () as total_count from {DOCUMENT_FROM}
            where {SCOPE_FILTER[scope]}
              and (%(scope)s = 'private' or %(team_id)s::uuid is null or d.team_id = %(team_id)s)
              and (%(pattern)s::text is null or d.title ilike %(pattern)s)
              and (%(file_type)s::text is null or d.file_type = %(file_type)s)
              and (%(statuses)s::text[] is null or d.status = any(%(statuses)s))
            order by {SORT_COLUMNS[sort]} {direction} nulls last, d.id
            limit %(limit)s offset %(offset)s
            """,
            {
                "team_id": team_id,
                "pattern": pattern,
                "file_type": file_type,
                "statuses": STATUS_FILTER[doc_status] if doc_status else None,
                "limit": page_size,
                "offset": (page - 1) * page_size,
                "scope": scope,
            },
        )
        rows = await cur.fetchall()
        total = rows[0]["total_count"] if rows else await _count_documents(
            conn, team_id, pattern, file_type, doc_status, scope
        )
    return DocumentPage(
        items=[DocumentOut.from_row(r) for r in rows], total=total, page=page, page_size=page_size
    )


# Fixed SQL fragments chosen by code (never built from user input).
SCOPE_FILTER = {
    "team": "d.meeting_id is null and d.owner_id is null",
    "private": "d.meeting_id is null and d.owner_id = auth.uid()",
}


def escape_like(text: str) -> str:
    """`50%` must match the text "50%", not "50 and anything"."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _count_documents(
    conn: DbConnection, team_id: UUID | None, pattern: str | None, file_type: str | None, doc_status: str | None,
    scope: Literal["team", "private"] = "team",
) -> int:
    """Total when the requested page is past the end (no rows to read the window count from)."""
    cur = await conn.execute(
        f"""
        select count(*) as n from public.documents d
        where {SCOPE_FILTER[scope]}
          and (%(scope)s = 'private' or %(team_id)s::uuid is null or d.team_id = %(team_id)s)
          and (%(pattern)s::text is null or d.title ilike %(pattern)s)
          and (%(file_type)s::text is null or d.file_type = %(file_type)s)
          and (%(statuses)s::text[] is null or d.status = any(%(statuses)s))
        """,
        {"team_id": team_id, "pattern": pattern, "file_type": file_type,
         "statuses": STATUS_FILTER[doc_status] if doc_status else None, "scope": scope},
    )
    row = await cur.fetchone()
    return int(row["n"]) if row else 0


@router.get("/suggestions")
async def question_suggestions(
    user: User, pool: Pool, team_id: Annotated[UUID | None, Query()] = None, limit: Annotated[int, Query(ge=1, le=8)] = 4,
    language: Annotated[Literal["ko", "en"], Query()] = "ko",
) -> SuggestionsOut:
    """Questions for an empty chat, from the heading titles of the team's ready documents
    (team documents only). language=en: English questions (Feature 2, no LLM call)."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select c.heading_path[cardinality(c.heading_path)] as heading, d.title
            from public.chunks c join public.documents d on d.id = c.document_id
            where d.status = 'ready' and cardinality(c.heading_path) > 0 and d.owner_id is null and d.meeting_id is null
              and (%(team_id)s::uuid is null or d.team_id = %(team_id)s)
            order by d.created_at desc, c.chunk_index
            limit 2000
            """,
            {"team_id": team_id},
        )
        rows = await cur.fetchall()
    titles = sorted({r["title"] for r in rows})
    return SuggestionsOut(questions=suggest_questions([r["heading"] for r in rows], titles, limit, language))


@router.post("/bulk-delete")
async def bulk_delete_documents(body: BulkDeleteRequest, user: User, pool: Pool, storage: Storage) -> BulkDeleteResult:
    """Delete several documents, one by one (each with its files). Reports what failed."""
    deleted: list[UUID] = []
    failed: list[UUID] = []
    for document_id in dict.fromkeys(body.document_ids):  # unique, order kept
        try:
            await _delete_one(pool, user, storage, document_id)
            deleted.append(document_id)
        except HTTPException:
            failed.append(document_id)
    return BulkDeleteResult(deleted=deleted, failed=failed)


@router.get("/{document_id}")
async def get_document(document_id: UUID, user: User, pool: Pool) -> DocumentOut:
    async with user_connection(pool, user.claims) as conn:
        return await _get_document(conn, document_id)


@router.get("/{document_id}/text")
async def get_document_text(document_id: UUID, user: User, pool: Pool, storage: Storage) -> ParsedDocument:
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
        cur = await conn.execute("select parsed_path from public.documents where id = %s", (document_id,))
        row = await cur.fetchone()
        meeting = await load_content(conn, document.meeting_id) if document.meeting_id else None
    if meeting is not None and document.status == "ready":  # a meeting has no file: its minutes as blocks
        return build_document(meeting)
    parsed_path = row["parsed_path"] if row else None
    if document.status != "ready" or not parsed_path:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The text is not available (status: {document.status}).")
    try:
        data = await storage.download(parsed_path, access_token=user.access_token)
    except StorageNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Extracted text not found. Try 'Reprocess'.") from exc
    return ParsedDocument.model_validate_json(data)


@router.get("/{document_id}/chunks")
async def get_document_chunks(document_id: UUID, user: User, pool: Pool) -> list[ChunkOut]:
    """All chunks of a document, in order. RLS: only members of the document's team see them."""
    async with user_connection(pool, user.claims) as conn:
        await _get_document(conn, document_id)  # 404 if the document is not visible
        cur = await conn.execute(
            """
            select id, chunk_index, chunk_type, content, heading_path, page_start, page_end,
                   char_count, token_estimate, metadata, content_morphs
            from public.chunks where document_id = %s order by chunk_index
            """,
            (document_id,),
        )
        rows = await cur.fetchall()
    return [ChunkOut.from_row(r) for r in rows]


@router.get("/{document_id}/file-url")
async def document_file_url(
    document_id: UUID,
    user: User,
    pool: Pool,
    storage: Storage,
    settings: Annotated[Settings, Depends(get_settings)],
    download: bool = False,
) -> FileUrlOut:
    """A signed URL for the ORIGINAL file (PDF preview / download), valid for a few minutes.

    Two checks, both as the user: the database row must be visible (RLS on documents), and
    Storage signs only objects the user's token may read (RLS on storage.objects)."""
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
        cur = await conn.execute("select file_path from public.documents where id = %s", (document_id,))
        row = await cur.fetchone()
    file_path = row["file_path"] if row else None
    if not file_path or document.status == "uploading":
        raise HTTPException(status.HTTP_409_CONFLICT, "The original file is not available yet.")
    name = f"{document.title}.{document.file_type}" if document.file_type else document.title
    try:
        url = await storage.create_signed_url(
            file_path,
            expires_in_s=settings.signed_url_ttl_s,
            access_token=user.access_token,
            download_name=name if download else None,
        )
    except StorageNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.") from exc
    except StorageError as exc:
        logger.error("signed_url_failed id=%s status=%s", document_id, exc.status_code)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not create a link to the file.") from exc
    return FileUrlOut(url=url, expires_in=settings.signed_url_ttl_s)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: UUID, user: User, pool: Pool, storage: Storage) -> Response:
    await _delete_one(pool, user, storage, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _delete_one(pool: DbPool, user: CurrentUser, storage: StorageClient, document_id: UUID) -> None:
    async with user_connection(pool, user.claims) as conn:
        await _get_file_document(conn, document_id)  # 404 if not visible
        cur = await conn.execute("select file_path, parsed_path from public.documents where id = %s", (document_id,))
        row = await cur.fetchone()
    paths = [p for p in (row["file_path"], row["parsed_path"]) if p] if row else []
    if paths:
        try:  # files first: if this fails the row stays, so nothing is left orphaned and invisible
            await storage.remove(paths, access_token=user.access_token)
        except StorageError as exc:
            logger.error("delete_storage_failed id=%s status=%s", document_id, exc.status_code)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not delete the stored file. Please try again.") from exc
    async with user_connection(pool, user.claims) as conn:
        await conn.execute("delete from public.documents where id = %s", (document_id,))


@router.post("/{document_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess_document(
    document_id: UUID,
    background: BackgroundTasks,
    user: User,
    pool: Pool,
    storage: Storage,
    gateway: Gateway,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DocumentOut:
    async with user_connection(pool, user.claims) as conn:
        document = await _get_file_document(conn, document_id)
        if document.status == "uploading":
            raise HTTPException(status.HTTP_409_CONFLICT, "The file is still uploading.")
        # Not while an embedding run is saving vectors for the old chunks (unless that run is dead).
        cur = await conn.execute(
            """
            update public.documents
            set status = 'processing', processing_stage = null, error_message = null, updated_at = now()
            where id = %s
              and (embedding_status <> 'embedding' or updated_at < now() - make_interval(mins => %s))
            returning id
            """,
            (document_id, EMBEDDING_STALE_MINUTES),
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "AI indexing is running. Try again when it has finished.")
        document = await _get_document(conn, document_id)
    background.add_task(
        process_document, document_id, user, pool, storage, gateway, ProcessingOptions.from_settings(settings)
    )
    return document


@router.post("/{document_id}/scan", status_code=status.HTTP_202_ACCEPTED)
async def rescan_document(
    document_id: UUID,
    background: BackgroundTasks,
    user: User,
    pool: Pool,
    gateway: Gateway,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DocumentOut:
    """Scan the chunks that are still "pending" (e.g. the guard model was unavailable at upload)."""
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
        if document.status != "ready":
            raise HTTPException(status.HTTP_409_CONFLICT, f"The document is not ready (status: {document.status}).")
        cur = await conn.execute(
            """
            update public.documents set injection_scan_status = 'scanning'
            where id = %s and (injection_scan_status <> 'scanning' or updated_at < now() - make_interval(mins => %s))
            returning id
            """,
            (document_id, EMBEDDING_STALE_MINUTES),
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "A scan is already running for this document.")
        document = await _get_document(conn, document_id)
    background.add_task(
        scan_document, document_id, lambda: user_connection(pool, user.claims), gateway, guard_config(settings), pool,
        only_pending=True,
    )
    return document


@router.post("/{document_id}/embed", status_code=status.HTTP_202_ACCEPTED)
async def embed_document_endpoint(
    document_id: UUID, background: BackgroundTasks, user: User, pool: Pool, gateway: Gateway
) -> DocumentOut:
    """Resume / retry embedding: only chunks without a vector (or from another model) are embedded."""
    async with user_connection(pool, user.claims) as conn:
        document = await _get_document(conn, document_id)
        if document.status != "ready":
            raise HTTPException(status.HTTP_409_CONFLICT, f"The document is not ready (status: {document.status}).")
        # Atomic claim: only one embedding run per document at a time.
        cur = await conn.execute(
            """
            update public.documents
            set embedding_status = 'embedding', embedding_error = null, updated_at = now()
            where id = %s
              and (embedding_status <> 'embedding' or updated_at < now() - make_interval(mins => %s))
            returning id
            """,
            (document_id, EMBEDDING_STALE_MINUTES),
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "AI indexing is already running for this document.")
        document = await _get_document(conn, document_id)
    background.add_task(embed_document, document_id, lambda: user_connection(pool, user.claims), gateway)
    return document
