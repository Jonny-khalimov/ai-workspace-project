"""Background processing: download -> parse (isolated process) -> save parsed JSON -> chunk ->
save chunks -> index keywords -> READY -> embed + injection scan (in parallel).

The document is `ready` as soon as chunks and keywords are saved: keyword search works
from that moment. Embedding runs afterwards and only updates embedding_status /
embedded_chunks, so a used-up embedding quota never makes the document unusable.

`process_document` is a plain async function with explicit inputs. Today FastAPI's
BackgroundTasks runs it after the response is sent; later a real job queue
(e.g. a worker reading jobs from Postgres or Redis) can call the very same function.

It is idempotent: running it again redoes the steps, overwrites the parsed JSON
(upsert) and REPLACES the chunks (delete + insert in one transaction), so a retry
or a "reprocess" click is always safe. On reprocess, chunks whose embedding text did
not change keep their old vector (embedding cache), so only new/changed chunks are embedded.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from uuid import UUID

from psycopg.types.json import Jsonb

from app.config import Settings
from apps.documents.embedding import embed_document
from apps.documents.injection_scan import scan_document
from apps.documents.schemas import ProcessingStage
from core.auth import CurrentUser
from core.db import DbPool, user_connection
from core.ingestion.chunking import Chunk, ChunkSettings, build_embedding_text, chunk_document
from core.ingestion.errors import ChunkingError, IngestionError
from core.ingestion.models import FILE_TYPES, FileType, ParsedDocument
from core.ingestion.registry import parse_isolated
from core.ingestion.safety import ParseLimits
from core.llm.gateway import LLMGateway
from core.retrieval.embedding import CachedEmbedding, match_cached
from core.retrieval.korean import to_content_morphs
from core.security.guard import GuardConfig
from core.storage import StorageClient, StorageError

logger = logging.getLogger(__name__)

GENERIC_ERROR = "Something went wrong while processing this file. Try 'Reprocess', or upload it again."
STORAGE_ERROR = "The stored file could not be read. Try 'Reprocess', or upload it again."
# Chunk metadata keys that describe its vector (copied together with a cached vector).
EMBEDDING_KEYS = ("embedding_model", "embedding_dim", "embedded_at", "embedding_text_hash")
CHUNKING_ERROR = "The text was extracted, but it could not be split into chunks. Try 'Reprocess'."


def chunk_settings(settings: Settings) -> ChunkSettings:
    return ChunkSettings(
        target_chars=settings.chunk_target_chars,
        max_chars=settings.chunk_max_chars,
        min_chars=settings.chunk_min_chars,
        overlap_sentences=settings.chunk_overlap_sentences,
        merge_small_articles=settings.chunk_merge_small_articles,
    )


def guard_config(settings: Settings) -> GuardConfig:
    return GuardConfig(
        threshold=settings.injection_threshold,
        window_tokens=settings.injection_window_tokens,
        concurrency=settings.injection_scan_concurrency,
        max_wait_s=settings.injection_scan_max_wait_s,
    )


@dataclass(frozen=True)
class ProcessingOptions:
    chunking: ChunkSettings = field(default_factory=ChunkSettings)
    limits: ParseLimits = field(default_factory=ParseLimits)
    guard: GuardConfig = field(default_factory=GuardConfig)
    guard_enabled: bool = True
    parse_workers: int = 2

    @classmethod
    def from_settings(cls, s: Settings) -> "ProcessingOptions":
        return cls(
            chunking=chunk_settings(s), limits=ParseLimits.from_settings(s), guard=guard_config(s),
            guard_enabled=s.injection_guard_enabled, parse_workers=s.parse_max_workers,
        )


async def process_document(
    document_id: UUID,
    user: CurrentUser,
    pool: DbPool,
    storage: StorageClient,
    gateway: LLMGateway,
    options: ProcessingOptions | None = None,
) -> None:
    """Runs AS THE USER (their DB claims + their Storage token), so RLS still applies."""
    options = options or ProcessingOptions()
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            "select org_id, team_id, file_path, file_type, title from public.documents where id = %s",
            (document_id,),
        )
        row = await cur.fetchone()
    if row is None or not row["file_path"] or row["file_type"] not in FILE_TYPES:
        logger.warning("process_document_skipped id=%s (not found or no file)", document_id)
        return
    file_path: str = row["file_path"]
    file_type: FileType = row["file_type"]
    parsed_path = f"{file_path.rsplit('/', 1)[0]}/parsed.json"

    try:
        await _set_stage(pool, user, document_id, "downloading")
        data = await storage.download(file_path, access_token=user.access_token)

        await _set_stage(pool, user, document_id, "parsing")
        # Step 11: safety limits + parsing in a SEPARATE PROCESS with a timeout and a memory cap,
        # so a malicious or broken file can't hang or crash the API.
        parsed = await parse_isolated(data, file_type, row["title"], options.limits, options.parse_workers)

        await _set_stage(pool, user, document_id, "saving")
        await storage.upload(
            parsed_path,
            parsed.model_dump_json().encode(),
            content_type="application/json",
            access_token=user.access_token,
            upsert=True,  # reprocessing overwrites the previous result
        )

        await _set_stage(pool, user, document_id, "chunking")
        # Chunking is CPU work in our own code: a thread keeps the server responsive.
        chunks = await asyncio.to_thread(_chunk, parsed, options.chunking)

        await _set_stage(pool, user, document_id, "saving_chunks")
        model = gateway.embedding.model if gateway.embedding else ""
        reused = await save_chunks(pool, user, document_id, row["org_id"], row["team_id"], chunks, model)

        await _set_stage(pool, user, document_id, "indexing_keywords")
        # Kiwi is CPU work too. Heading path + content are indexed (see build_embedding_text),
        # so "15일을 부여한다" under "제10조(연차휴가)" is found by a search for 연차.
        morphs = await asyncio.to_thread(lambda: [to_content_morphs(build_embedding_text(c)) for c in chunks])
        await save_keywords_and_finish(pool, user, document_id, chunks, morphs, reused, parsed.page_count, parsed_path)
        logger.info(
            "document_ready id=%s type=%s blocks=%d chunks=%d warnings=%d embeddings_reused=%d to_embed=%d",
            document_id, file_type, len(parsed.blocks), len(chunks), len(parsed.warnings),
            reused, len(chunks) - reused,
        )
    except IngestionError as exc:
        logger.info("document_failed id=%s reason=%s", document_id, type(exc).__name__)
        await _fail(pool, user, document_id, exc.user_message)
    except StorageError:
        logger.exception("document_failed id=%s (storage)", document_id)
        await _fail(pool, user, document_id, STORAGE_ERROR)
    except Exception:
        # Full details in the logs only; the user gets a friendly message.
        logger.exception("document_failed id=%s (unexpected)", document_id)
        await _fail(pool, user, document_id, GENERIC_ERROR)
        return

    # The document is ready (keyword search works). Now the slow parts, which may be stopped
    # by free quotas: embedding (Gemini) and the injection scan (Groq), side by side.
    connect = lambda: user_connection(pool, user.claims)  # noqa: E731
    jobs = [embed_document(document_id, connect, gateway)]
    if options.guard_enabled:
        jobs.append(scan_document(document_id, connect, gateway, options.guard, pool))
    await asyncio.gather(*jobs)


def _chunk(parsed: ParsedDocument, settings: ChunkSettings) -> list[Chunk]:
    try:
        return chunk_document(parsed, settings)
    except Exception as exc:
        logger.exception("chunking_failed title=%s", parsed.title)
        raise ChunkingError(CHUNKING_ERROR) from exc


async def save_chunks(
    pool: DbPool,
    user: CurrentUser,
    document_id: UUID,
    org_id: UUID,
    team_id: UUID,
    chunks: list[Chunk],
    embedding_model: str,
) -> int:
    """ONE transaction: delete the old chunks and insert the new ones. Returns how many
    new chunks got an embedding from the cache.

    Either everything is saved or nothing is: a crash halfway never leaves a document
    with half its chunks, and reprocessing never duplicates them.

    Embedding cache: before deleting, read the old vectors made by the CURRENT model,
    keyed by embedding_text_hash. A new chunk with the same hash (same heading path +
    content) gets that vector copied, so it is not embedded (or charged) again.
    """
    async with user_connection(pool, user.claims) as conn:  # one transaction (see user_connection)
        cur = await conn.execute(
            """
            select metadata->>'embedding_text_hash' as hash, embedding::text as vector, metadata
            from public.chunks
            where document_id = %s and embedding is not null and metadata->>'embedding_model' = %s
            """,
            (document_id, embedding_model),
        )
        cache = {
            r["hash"]: CachedEmbedding(r["vector"], {k: r["metadata"].get(k) for k in EMBEDDING_KEYS})
            for r in await cur.fetchall()
            if r["hash"]
        }
        cached = match_cached([build_embedding_text(c) for c in chunks], cache)
        rows = [
            (
                document_id, org_id, team_id, c.content, c.chunk_type, c.heading_path,
                c.heading_path[-1] if c.heading_path else None,  # section_title: the nearest heading
                c.page_start, c.page_end, c.chunk_index, c.char_count, c.token_estimate,
                Jsonb({
                    "block_orders": c.block_orders, "overlap_chars": c.overlap_chars, "context": c.context,
                    **({"meeting_id": c.meeting_id, "meeting_date": c.meeting_date, "start_s": c.start_s}
                       if c.meeting_id else {}),
                    **(hit.metadata if hit else {}),
                }),
                hit.vector if hit else None,
            )
            for c, hit in zip(chunks, cached, strict=True)
        ]
        await conn.execute("delete from public.chunks where document_id = %s", (document_id,))
        if rows:
            async with conn.cursor() as cur:
                await cur.executemany(
                    """
                    insert into public.chunks
                      (document_id, org_id, team_id, content, chunk_type, heading_path, section_title,
                       page_start, page_end, chunk_index, char_count, token_estimate, metadata, embedding)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::extensions.vector)
                    """,
                    rows,
                )
    reused = sum(hit is not None for hit in cached)
    logger.info("embedding_cache document=%s chunks=%d reused=%d to_embed=%d", document_id, len(chunks), reused, len(chunks) - reused)
    return reused


async def save_keywords_and_finish(
    pool: DbPool,
    user: CurrentUser,
    document_id: UUID,
    chunks: list[Chunk],
    morphs: list[str],
    reused: int,
    page_count: int | None,
    parsed_path: str | None,
) -> None:
    """ONE transaction: store each chunk's Kiwi terms (Postgres fills tsv from them) and
    mark the document ready. Keyword search works from here on, before any embedding."""
    to_embed = len(chunks) - reused
    async with user_connection(pool, user.claims) as conn:
        async with conn.cursor() as cur:
            await cur.executemany(
                "update public.chunks set content_morphs = %s where document_id = %s and chunk_index = %s",
                [(m, document_id, c.chunk_index) for c, m in zip(chunks, morphs, strict=True)],
            )
        await conn.execute(
            """
            update public.documents
            set status = 'ready', processing_stage = null, error_message = null,
                parsed_path = %s, page_count = %s, chunk_count = %s,
                embedding_status = %s, embedded_chunks = %s, embedding_error = null,
                injection_scan_status = 'pending', injection_flagged_chunks = 0, updated_at = now()
            where id = %s
            """,
            (parsed_path, page_count, len(chunks), "embedding" if to_embed else "done", reused, document_id),
        )


async def _set_stage(pool: DbPool, user: CurrentUser, document_id: UUID, stage: ProcessingStage) -> None:
    # Each stage is its own short transaction, so the UI (polling) sees progress right away.
    async with user_connection(pool, user.claims) as conn:
        await conn.execute(
            """
            update public.documents
            set status = 'processing', processing_stage = %s, error_message = null, updated_at = now()
            where id = %s
            """,
            (stage, document_id),
        )


async def _fail(pool: DbPool, user: CurrentUser, document_id: UUID, message: str) -> None:
    try:
        async with user_connection(pool, user.claims) as conn:
            await conn.execute(
                """
                update public.documents
                set status = 'failed', processing_stage = null, error_message = %s, updated_at = now()
                where id = %s
                """,
                (message, document_id),
            )
    except Exception:
        logger.exception("document_fail_update_failed id=%s", document_id)
