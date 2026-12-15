"""Chunk output model and chunking settings."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

type ChunkType = Literal["text", "table"]


@dataclass(frozen=True)
class ChunkSettings:
    """Sizes are in CHARACTERS: the Korean chars-per-token ratio differs by model."""

    target_chars: int = 600  # aim for about this size
    max_chars: int = 1000  # hard limit (except one sentence/table row that is longer by itself)
    min_chars: int = 150  # smaller text chunks are merged with a neighbour in the same section
    overlap_sentences: int = 1  # repeated at the start of the next text chunk in the same section
    # False (default): one 제N조 per chunk, even if it is tiny -> precise citations.
    # True: merge tiny neighbouring articles of the same chapter (for comparing in evaluation).
    merge_small_articles: bool = False

    def __post_init__(self) -> None:
        if not 0 < self.min_chars < self.target_chars <= self.max_chars:
            raise ValueError("chunk sizes must satisfy 0 < min < target <= max")
        if self.overlap_sentences < 0:
            raise ValueError("overlap_sentences must be >= 0")


class Chunk(BaseModel):
    content: str  # the text itself, WITHOUT the heading path (see build_embedding_text)
    chunk_type: ChunkType
    # Always starts with the document title: ["취업규칙", "제3장 휴가", "제10조(연차휴가)"]
    heading_path: list[str] = Field(default_factory=list)
    page_start: int | None = None
    page_end: int | None = None
    chunk_index: int = 0
    char_count: int = 0
    token_estimate: int = 0
    block_orders: list[int] = Field(default_factory=list)  # which ParsedDocument blocks it came from
    overlap_chars: int = 0  # leading characters copied from the previous chunk (overlap)
    # Tables only: the caption / sentence before the table (max 150 chars). Kept OUT of
    # `content`, so a citation of the table never quotes the caption as table content.
    context: str | None = None
    # Meetings (Feature 3): stored in chunks.metadata, so a citation can open the recording at this time.
    meeting_id: str | None = None
    meeting_date: str | None = None  # YYYY-MM-DD
    start_s: float | None = None


def build_embedding_text(chunk: Chunk) -> str:
    """The text we embed (Step 6): '[인사규정 > 제3장 휴가 > 제12조 연차휴가]\\n본문…'.

    Prefixing the section path ("contextual chunk header", which always starts with the
    document title) lets a chunk like "15일을 부여한다." be found by a question about
    연차휴가, even though the word is only in its heading. A table's caption is added
    too. The stored `content` stays clean, without header or caption.
    """
    parts = []
    if chunk.heading_path:
        parts.append(f"[{' > '.join(chunk.heading_path)}]")
    if chunk.context:
        parts.append(chunk.context)
    parts.append(chunk.content)
    return "\n".join(parts)
