"""DOCX with python-docx.

- Walks the document body in order, so paragraphs and tables stay interleaved.
- Heading styles ("Heading 1", "Title", Korean Word's "제목 1") -> heading + section_title.
- List styles or numbered paragraphs -> list.
- Tables -> Markdown (a merged cell is shown once).
"""

import io
import re
import zipfile

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from core.ingestion.base import BlockBuilder
from core.ingestion.cleanup import markdown_table
from core.ingestion.errors import ParseError
from core.ingestion.models import FileType, ParsedDocument

HEADING_STYLE_PREFIXES = ("heading", "title", "제목")


class DocxParser:
    file_type: FileType = "docx"

    def parse(self, data: bytes, title: str) -> ParsedDocument:
        try:
            document = Document(io.BytesIO(data))
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ParseError("This Word file is damaged and could not be opened.") from exc

        builder = BlockBuilder()
        for child in document.element.body.iterchildren():
            if child.tag == qn("w:p"):
                paragraph = Paragraph(child, document)
                kind = self._kind(paragraph)
                metadata = {"level": self._level(paragraph)} if kind == "heading" else None
                builder.add(kind, paragraph.text, metadata=metadata)
            elif child.tag == qn("w:tbl"):
                builder.add("table", self._table(Table(child, document)))
        return ParsedDocument(title=title, file_type="docx", blocks=builder.blocks)

    @staticmethod
    def _kind(paragraph: Paragraph) -> str:
        style = (paragraph.style.name if paragraph.style is not None else "").lower()
        if style.startswith(HEADING_STYLE_PREFIXES):
            return "heading"
        p_pr = paragraph._p.pPr  # numbering properties = a bulleted/numbered list item
        if "list" in style or (p_pr is not None and p_pr.numPr is not None):
            return "list"
        return "paragraph"

    @staticmethod
    def _level(paragraph: Paragraph) -> int:
        """'Title' -> 0, 'Heading 2' / '제목 2' -> 2 (used by the chunker to nest sections)."""
        style = (paragraph.style.name if paragraph.style is not None else "").lower()
        if style.startswith("title"):
            return 0
        match = re.search(r"(\d+)\s*$", style)
        return int(match.group(1)) if match else 1

    @staticmethod
    def _table(table: Table) -> str:
        rows = []
        for row in table.rows:
            cells: list[str] = []
            previous = None
            for cell in row.cells:
                # python-docx repeats a horizontally merged cell; show its text only once.
                cells.append("" if cell._tc is previous else cell.text)
                previous = cell._tc
            rows.append(cells)
        return markdown_table(rows)
