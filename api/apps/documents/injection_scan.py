"""Scan a document's chunks for prompt injection and save the verdicts.

Runs after the document is `ready`, next to embedding (different providers: the guard is on
Groq, embeddings on Gemini), so a slow scan never delays keyword search. Also used by
POST /documents/{id}/scan ("rescan" after the guard model was unavailable).

Per chunk (chunks.metadata):  injection_score, injection_flagged, injection_scan, injection_model
Per document:                 injection_scan_status, injection_flagged_chunks, injection_scanned_at
"""

import logging
from uuid import UUID

from psycopg.types.json import Jsonb

from apps.documents.embedding import Connect
from core.db import DbPool
from core.llm.gateway import LLMGateway
from core.observability.usage import usage_scope
from core.security.events import record_security_event
from core.security.guard import GuardConfig, GuardScanner

logger = logging.getLogger(__name__)


async def scan_document(
    document_id: UUID,
    connect: Connect,
    gateway: LLMGateway,
    config: GuardConfig,
    pool: DbPool,
    *,
    only_pending: bool = False,
) -> None:
    """Scan (or rescan) the chunks (LLM usage is attributed to this document)."""
    with usage_scope(document_id=document_id):
        await _scan_document(document_id, connect, gateway, config, pool, only_pending=only_pending)


async def _scan_document(
    document_id: UUID,
    connect: Connect,
    gateway: LLMGateway,
    config: GuardConfig,
    pool: DbPool,
    *,
    only_pending: bool = False,
) -> None:
    """Scan (or rescan) the chunks; never raises (the document stays usable either way)."""
    try:
        async with connect() as conn:
            cur = await conn.execute(
                "select org_id, uploaded_by from public.documents where id = %s", (document_id,)
            )
            doc = await cur.fetchone()
            if doc is None:
                return
            await conn.execute(
                "update public.documents set injection_scan_status = 'scanning' where id = %s", (document_id,)
            )
            cur = await conn.execute(
                """
                select id, content, metadata->>'injection_scan' as scan
                from public.chunks where document_id = %s order by chunk_index
                """,
                (document_id,),
            )
            rows = await cur.fetchall()
        todo = [r for r in rows if not only_pending or r["scan"] != "done"]
        verdicts = await GuardScanner(gateway, config).scan([r["content"] for r in todo])

        async with connect() as conn:
            async with conn.cursor() as cur:
                await cur.executemany(
                    "update public.chunks set metadata = metadata || %s where id = %s",
                    [
                        (Jsonb({"injection_score": None if v.score is None else round(v.score, 4),
                                "injection_flagged": v.flagged, "injection_scan": v.status,
                                "injection_model": v.model}), r["id"])
                        for r, v in zip(todo, verdicts, strict=True)
                    ],
                )
            cur = await conn.execute(
                """
                update public.documents d set
                  injection_flagged_chunks = s.flagged,
                  injection_scan_status = case when s.pending = 0 then 'done' else 'pending' end,
                  injection_scanned_at = case when s.pending = 0 then now() else d.injection_scanned_at end
                from (
                  select count(*) filter (where (metadata->>'injection_flagged')::boolean) as flagged,
                         count(*) filter (where coalesce(metadata->>'injection_scan', 'pending') <> 'done') as pending,
                         max((metadata->>'injection_score')::float) as max_score
                  from public.chunks where document_id = %s
                ) s
                where d.id = %s
                returning s.flagged, s.pending, s.max_score
                """,
                (document_id, document_id),
            )
            summary = await cur.fetchone()
        flagged_now = sum(v.flagged for v in verdicts)
        logger.info(
            "injection_scan document=%s scanned=%d flagged_now=%d pending=%s",
            document_id, len(todo), flagged_now, summary["pending"] if summary else "?",
        )
        if flagged_now:
            await record_security_event(
                pool, "injection_flagged", org_id=doc["org_id"], user_id=doc["uploaded_by"],
                details={"document_id": str(document_id), "flagged_chunks": flagged_now,
                         "max_score": summary["max_score"] if summary else None},
            )
    except Exception:  # noqa: BLE001  (a failed scan leaves "pending"; the document still works)
        logger.exception("injection_scan_failed document=%s", document_id)
        try:
            async with connect() as conn:
                await conn.execute(
                    "update public.documents set injection_scan_status = 'pending' where id = %s", (document_id,)
                )
        except Exception:  # noqa: BLE001
            logger.exception("injection_scan_status_update_failed document=%s", document_id)
