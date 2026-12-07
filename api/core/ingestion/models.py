"""The shared output of every parser.

Every format (PDF, DOCX, XLSX, HWP, HWPX) is turned into the SAME shape, so the
next steps (chunking, embeddings, search) and the other products (meetings,
lease checker) only ever deal with one format.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

type FileType = Literal["pdf", "docx", "xlsx", "hwp", "hwpx"]
type BlockType = Literal["heading", "paragraph", "table", "list"]

FILE_TYPES: tuple[FileType, ...] = ("pdf", "docx", "xlsx", "hwp", "hwpx")

MIME_TYPES: dict[FileType, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "hwp": "application/x-hwp",
    "hwpx": "application/hwp+zip",
}


class Block(BaseModel):
    type: BlockType
    text: str  # tables are Markdown tables
    page_number: int | None = None  # PDF only (other formats have no fixed pages)
    section_title: str | None = None  # nearest heading above (or the sheet name for XLSX)
    order: int = 0  # position in the document, 0-based
    metadata: dict[str, Any] = Field(default_factory=dict)  # e.g. {"possibly_scanned": true}


class ParsedDocument(BaseModel):
    title: str
    file_type: FileType
    page_count: int | None = None  # PDF pages / XLSX sheets; None when the format has no pages
    blocks: list[Block] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)  # shown to the user, e.g. scanned pages

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)
