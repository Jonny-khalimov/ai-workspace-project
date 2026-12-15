"""Put a meeting into the same search index as the documents.

A meeting gets ONE row in public.documents (meeting_id set, no file). Its chunks go through the same
steps as a document's chunks: Kiwi keywords, embeddings, injection scan, RLS. So chat, search,
citations, the semantic cache and the agent's tools work on meetings without any new code there.

Running it again (after an edit) replaces the chunks; unchanged ones keep their vector.
"""

import asyncio
import logging
from uuid import UUID

from apps.documents.embedding import embed_document
from apps.documents.injection_scan import scan_document
from apps.documents.processing import save_chunks, save_keywords_and_finish
from apps.meetings.content import build_chunks, index_title
from apps.meetings.store import load_content
from core.auth import CurrentUser
from core.db import DbPool, user_connection
from core.ingestion.chunking import build_embedding_text
from core.llm.gateway import LLMGateway
from core.retrieval.korean import to_content_morphs
from core.security.guard import GuardConfig

logger = logging.getLogger(__name__)


async def index_meeting(meeting_id: UUID, user: CurrentUser, pool: DbPool, gateway: LLMGateway) -> UUID | None:
    """Chunks + keywords (the meeting can be found from here on). Returns the documents id."""
    async with user_connection(pool, user.claims) as conn:
        content = await load_content(conn, meeting_id)
        if content is None:
            return None
        cur = await conn.execute(
            """
            insert into public.documents (org_id, team_id, owner_id, title, status, uploaded_by, meeting_id)
            select org_id, team_id, owner_id, %s, 'processing', created_by, id from public.meetings where id = %s
            on conflict (meeting_id) do update set title = excluded.title
            returning id, org_id, team_id
            """,
            (index_title(content.title, content.meeting_date), meeting_id),
        )
        document = await cur.fetchone()
    assert document is not None
    chunks = build_chunks(content)
    model = gateway.embedding.model if gateway.embedding else ""
    reused = await save_chunks(pool, user, document["id"], document["org_id"], document["team_id"], chunks, model)
    morphs = await asyncio.to_thread(lambda: [to_content_morphs(build_embedding_text(c)) for c in chunks])
    await save_keywords_and_finish(pool, user, document["id"], chunks, morphs, reused, None, None)
    logger.info("meeting_indexed id=%s chunks=%d embeddings_reused=%d", meeting_id, len(chunks), reused)
    return document["id"]  # type: ignore[no-any-return]


async def finish_index(
    document_id: UUID, user: CurrentUser, pool: DbPool, gateway: LLMGateway, guard: GuardConfig | None
) -> None:
    """Vectors and injection scan. Both stop politely at a free-tier limit; keyword search works anyway."""
    connect = lambda: user_connection(pool, user.claims)  # noqa: E731
    jobs = [embed_document(document_id, connect, gateway)]
    if guard is not None:
        jobs.append(scan_document(document_id, connect, gateway, guard, pool))
    await asyncio.gather(*jobs)
