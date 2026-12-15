"""Loading a whole document's chunks (as the user) for summarize / compare."""

from dataclasses import dataclass
from uuid import UUID

from core.agents.tools.base import ToolContext
from core.db import user_connection
from core.rag.prompt import PromptSource
from core.retrieval.meeting import MeetingRef


@dataclass(frozen=True)
class DocChunk:
    id: UUID
    index: int
    content: str  # WITHOUT the overlap sentence copied from the previous chunk
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    chunk_type: str
    flagged: bool = False  # Step 11: Prompt Guard verdict
    unscanned: bool = False
    meeting: MeetingRef | None = None

    def source(self, n: int, document_id: UUID, document_title: str) -> PromptSource:
        return PromptSource(
            n=n, chunk_id=self.id, document_id=document_id, document_title=document_title,
            heading_path=self.heading_path, page_start=self.page_start, page_end=self.page_end,
            content=self.content, flagged=self.flagged, unscanned=self.unscanned, meeting=self.meeting,
        )


async def load_chunks(ctx: ToolContext, document_id: UUID, chunk_ids: list[UUID] | None = None) -> list[DocChunk]:
    """All chunks of a document in reading order (or only `chunk_ids`). RLS applies."""
    where, params = ("document_id = %s", [document_id])
    if chunk_ids is not None:
        where += " and id = any(%s)"
        params.append(chunk_ids)  # type: ignore[arg-type]
    async with user_connection(ctx.pool, ctx.claims) as conn:
        cur = await conn.execute(
            f"select id, chunk_index, content, heading_path, page_start, page_end, chunk_type, "
            f"coalesce((metadata ->> 'overlap_chars')::int, 0) as overlap, "
            f"coalesce((metadata ->> 'injection_flagged')::boolean, false) as flagged, "
            f"coalesce(metadata ->> 'injection_scan', 'pending') <> 'done' as unscanned, "
            f"case when metadata ? 'meeting_id' then metadata end as meeting from public.chunks "
            f"where {where} order by chunk_index",
            params,
        )
        rows = await cur.fetchall()
    return [
        DocChunk(
            id=r["id"], index=r["chunk_index"], content=r["content"][r["overlap"]:].strip(),
            heading_path=list(r["heading_path"] or []), page_start=r["page_start"], page_end=r["page_end"],
            chunk_type=r["chunk_type"], flagged=r["flagged"], unscanned=r["unscanned"],
            meeting=MeetingRef.from_metadata(r["meeting"]),
        )
        for r in rows
    ]
