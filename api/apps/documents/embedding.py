"""Embed a document's chunks and track progress on the document row.

Resumable: only chunks WITHOUT a vector (or with a vector from another model) are
embedded, and every batch is saved as soon as it returns. If the quota runs out
halfway, the saved vectors stay, and running this again finishes only the rest.

Used by the pipeline (after the document is ready), by POST /documents/{id}/embed
and by scripts/reembed.py. `connect` decides who runs the queries: the user (RLS)
in the API, an admin connection in the script.
"""

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbConnection
from core.ingestion.chunking import Chunk, build_embedding_text
from core.llm.gateway import LLMGateway
from core.observability.usage import usage_scope
from core.retrieval.embedding import EmbedItem, Embedded, EmbedRunResult, embed_in_batches, needs_embedding, to_pgvector

logger = logging.getLogger(__name__)

type Connect = Callable[[], AbstractAsyncContextManager[DbConnection]]

QUOTA_MESSAGE = (
    "AI index paused: the free embedding quota is used up for now. "
    "Keyword search works. Use 'Retry indexing' later."
)
FAILED_MESSAGE = "AI indexing failed. Keyword search still works. Use 'Retry indexing' to try again."

# Chunks that need a vector: none yet, or one from a different model than the current one.
STALE_CHUNK_SQL = "(c.embedding is null or c.metadata->>'embedding_model' is distinct from %(model)s)"


def embedding_text_for_row(row: dict[str, Any]) -> str:
    """Rebuild the exact embedding text from a stored chunk (same as at chunking time)."""
    chunk = Chunk(
        content=row["content"],
        chunk_type=row["chunk_type"],
        heading_path=row["heading_path"],
        context=(row["metadata"] or {}).get("context"),
    )
    return build_embedding_text(chunk)


async def embed_document(document_id: UUID, connect: Connect, gateway: LLMGateway) -> EmbedRunResult | None:
    """Embed the chunks that still need it (LLM usage is attributed to this document)."""
    with usage_scope(document_id=document_id):
        return await _embed_document(document_id, connect, gateway)


async def _embed_document(document_id: UUID, connect: Connect, gateway: LLMGateway) -> EmbedRunResult | None:
    """Embed the chunks that still need it; set embedding_status / embedded_chunks / embedding_error."""
    if gateway.embedding is None:
        raise RuntimeError("No embedding model configured")
    model = gateway.embedding.model

    async with connect() as conn:
        cur = await conn.execute(
            """
            select c.id, c.content, c.chunk_type, c.heading_path, c.metadata,
                   c.embedding is not null as has_embedding
            from public.chunks c where c.document_id = %s order by c.chunk_index
            """,
            (document_id,),
        )
        rows = await cur.fetchall()
    pending = [r for r in rows if needs_embedding(r["has_embedding"], r["metadata"] or {}, model)]
    embedded = len(rows) - len(pending)
    await _set_status(connect, document_id, "embedding" if pending else "done", embedded, None)
    if not pending:
        return EmbedRunResult(embedded=0, remaining=0)

    logger.info("embedding_start document=%s total=%d already_done=%d to_embed=%d", document_id, len(rows), embedded, len(pending))

    async def save(batch: list[Embedded]) -> None:
        nonlocal embedded
        async with connect() as conn:  # one short transaction per batch: progress is visible right away
            async with conn.cursor() as cur:
                await cur.executemany(
                    "update public.chunks set embedding = %s::extensions.vector, metadata = metadata || %s where id = %s",
                    [(to_pgvector(e.vector), Jsonb(e.metadata), e.item.id) for e in batch],
                )
            embedded += len(batch)
            await conn.execute(
                "update public.documents set embedded_chunks = %s, updated_at = now() where id = %s",
                (embedded, document_id),
            )

    items = [EmbedItem(r["id"], embedding_text_for_row(r)) for r in pending]
    try:
        result = await embed_in_batches(items, gateway, save)
    except Exception:
        # Never leave a document stuck in 'embedding'. Details in the logs only.
        logger.exception("embedding_crashed document=%s", document_id)
        await _set_status(connect, document_id, "partial" if embedded else "failed", embedded, FAILED_MESSAGE)
        return None

    if result.error is None:
        await _set_status(connect, document_id, "done", embedded, None)
    else:
        message = QUOTA_MESSAGE if result.error.quota else FAILED_MESSAGE
        await _set_status(connect, document_id, "partial" if embedded else "failed", embedded, message)
    logger.info(
        "embedding_finished document=%s embedded_now=%d total_with_vector=%d remaining=%d",
        document_id, result.embedded, embedded, result.remaining,
    )
    return result


async def _set_status(connect: Connect, document_id: UUID, status: str, embedded: int, error: str | None) -> None:
    async with connect() as conn:
        await conn.execute(
            """
            update public.documents
            set embedding_status = %s, embedded_chunks = %s, embedding_error = %s, updated_at = now()
            where id = %s
            """,
            (status, embedded, error, document_id),
        )
