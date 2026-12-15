"""API response shapes for documents."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

type DocumentStatus = Literal["uploading", "processing", "ready", "failed"]
type ProcessingStage = Literal[
    "uploading", "downloading", "parsing", "saving", "chunking", "saving_chunks", "indexing_keywords"
]
# Runs after the document is ready: pending -> embedding -> done | partial | failed.
type EmbeddingStatus = Literal["pending", "embedding", "done", "partial", "failed"]
# Step 11 prompt-injection scan: pending (not yet / guard unavailable) -> scanning -> done.
type InjectionScanStatus = Literal["pending", "scanning", "done"]

# Columns selected for DocumentOut (one place, so every query returns the same shape).
DOCUMENT_COLUMNS = """
    d.id, d.org_id, d.team_id, d.title, d.file_type, d.file_size, d.mime_type, d.status,
    d.processing_stage, d.error_message, d.page_count, d.chunk_count, d.uploaded_by,
    d.embedding_status, d.embedded_chunks, d.embedding_error,
    d.injection_scan_status, d.injection_flagged_chunks, d.owner_id, d.meeting_id,
    p.full_name as uploaded_by_name, d.created_at, d.updated_at
"""
DOCUMENT_FROM = "public.documents d left join public.profiles p on p.id = d.uploaded_by"


class DocumentOut(BaseModel):
    id: UUID
    org_id: UUID
    team_id: UUID
    title: str
    file_type: str | None
    file_size: int | None
    mime_type: str | None
    status: DocumentStatus
    processing_stage: ProcessingStage | None
    error_message: str | None
    page_count: int | None
    chunk_count: int | None
    embedding_status: EmbeddingStatus
    embedded_chunks: int  # chunks that have a vector ("AI index 12/19")
    embedding_error: str | None
    injection_scan_status: InjectionScanStatus
    injection_flagged_chunks: int  # > 0 = show the ⚠️ badge
    uploaded_by: UUID | None
    uploaded_by_name: str | None
    created_at: datetime
    updated_at: datetime
    # Feature 2: "My documents". private = only the owner can see it (team_id is just an anchor).
    owner_id: UUID | None = None
    private: bool = False
    meeting_id: UUID | None = None  # Feature 3: this is the search-index entry of a meeting, not a file

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "DocumentOut":
        return cls.model_validate({**row, "private": row.get("owner_id") is not None})


class ChunkOut(BaseModel):
    id: UUID
    chunk_index: int
    chunk_type: Literal["text", "table"]
    content: str
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    char_count: int | None
    token_estimate: int | None
    block_orders: list[int]
    overlap_chars: int  # leading characters repeated from the previous chunk
    context: str | None  # tables: caption / sentence before the table (not part of content)
    search_terms: str | None  # content_morphs: the Kiwi terms the keyword index uses (debug view)
    injection_score: float | None  # Prompt Guard probability (0-1); None = not scanned
    injection_flagged: bool
    injection_scan: InjectionScanStatus

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "ChunkOut":
        metadata = row.get("metadata") or {}
        return cls(
            **{k: row[k] for k in ("id", "chunk_index", "chunk_type", "content", "heading_path",
                                   "page_start", "page_end", "char_count", "token_estimate")},
            block_orders=metadata.get("block_orders", []),
            overlap_chars=metadata.get("overlap_chars", 0),
            context=metadata.get("context"),
            search_terms=row.get("content_morphs"),
            injection_score=metadata.get("injection_score"),
            injection_flagged=bool(metadata.get("injection_flagged")),
            injection_scan="done" if metadata.get("injection_scan") == "done" else "pending",
        )


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    total: int  # matching documents over all pages
    page: int
    page_size: int


class FileUrlOut(BaseModel):
    url: str
    expires_in: int  # seconds


class BulkDeleteRequest(BaseModel):
    document_ids: list[UUID] = Field(min_length=1, max_length=100)


class BulkDeleteResult(BaseModel):
    deleted: list[UUID]
    failed: list[UUID]  # not found / no access / storage error


class SuggestionsOut(BaseModel):
    questions: list[str]
