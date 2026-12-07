"""Common parser interface + a helper that builds blocks consistently."""

import re
from typing import Any, Protocol

from core.ingestion.cleanup import clean_inline, clean_text
from core.ingestion.models import Block, BlockType, FileType, ParsedDocument

_HAS_WORD = re.compile(r"\w")


class Parser(Protocol):
    """One per format. Pure function of the bytes: no network, no database."""

    file_type: FileType

    def parse(self, data: bytes, title: str) -> ParsedDocument: ...


class BlockBuilder:
    """Collects blocks in document order and tracks the current section title.

    Every parser uses it, so `order` and `section_title` work the same everywhere.
    """

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self.section_title: str | None = None

    def add(
        self,
        type_: BlockType,
        text: str,
        *,
        page_number: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        text = clean_inline(text) if type_ == "heading" else text if type_ == "table" else clean_text(text)
        if not text or (type_ != "table" and not _HAS_WORD.search(text)):
            return  # empty, or only symbols like a lone "●"
        if type_ == "heading":
            self.section_title = text  # the heading starts a new section (and belongs to it)
        self.blocks.append(
            Block(
                type=type_,
                text=text,
                page_number=page_number,
                section_title=self.section_title,
                order=len(self.blocks),
                metadata=metadata or {},
            )
        )

    def start_section(self, title: str) -> None:
        """Set the section without adding a block (e.g. an XLSX sheet name)."""
        self.section_title = clean_inline(title) or None
