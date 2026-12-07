"""PDF with PyMuPDF.

- Keeps page numbers on every block.
- Headings: lines whose font is clearly bigger than the body text (most common size).
- Tables: PyMuPDF's table finder -> Markdown; text inside a table is not repeated as paragraphs.
- Headers/footers: lines repeated at the top/bottom of many pages, and page numbers, are dropped.
- A page with almost no text is marked "possibly scanned" (no OCR yet).
"""

import re
from collections import Counter
from dataclasses import dataclass

import pymupdf

from core.ingestion.base import BlockBuilder
from core.ingestion.cleanup import (
    clean_inline,
    is_page_number,
    is_repeated,
    looks_like_list_item,
    markdown_table,
    repeated_lines,
)
from core.ingestion.errors import EncryptedDocumentError, ParseError
from core.ingestion.models import FileType, ParsedDocument

HEADING_SIZE_RATIO = 1.2  # font this much bigger than the body = heading
MAX_HEADING_CHARS = 120
SCANNED_MAX_CHARS = 20  # fewer visible characters than this = probably an image of text

type Rect = tuple[float, float, float, float]


@dataclass
class _TextBlock:
    y: float
    text: str
    size: float  # largest font size in the block
    bottom: float = 0.0


# A line that ends like this finished its sentence; otherwise the next line continues it.
_SENTENCE_END = re.compile(r"(?:[.?!。…:]|다)[\"'”’)\]]*$")
_NEW_PARAGRAPH = re.compile(r"^(?:제\s*\d+\s*[조장절편]|부\s*칙)")


@dataclass
class _Page:
    number: int
    blocks: list[_TextBlock]
    tables: list[tuple[float, str]]  # (y, markdown)
    char_count: int


class PdfParser:
    file_type: FileType = "pdf"

    def parse(self, data: bytes, title: str) -> ParsedDocument:
        try:
            doc = pymupdf.open(stream=data, filetype="pdf")
        except (pymupdf.FileDataError, RuntimeError) as exc:
            raise ParseError("This PDF is damaged and could not be opened.") from exc
        with doc:
            if doc.needs_pass:
                raise EncryptedDocumentError("This PDF is password-protected. Upload an unprotected copy.")
            pages = [self._read_page(page) for page in doc]
            page_count = doc.page_count

        body_size = self._body_font_size(pages)
        # Heading level by font size: the biggest heading font = level 1, the next = level 2, ...
        heading_sizes = sorted(
            {b.size for p in pages for b in p.blocks if self._kind(b, body_size) == "heading"}, reverse=True
        )
        repeated = repeated_lines([[b.text for b in p.blocks] for p in pages])
        builder = BlockBuilder()
        scanned_pages: list[int] = []

        for page in pages:
            possibly_scanned = page.char_count < SCANNED_MAX_CHARS
            if possibly_scanned:
                scanned_pages.append(page.number)
            metadata = {"possibly_scanned": True} if possibly_scanned else None
            edge = {*range(2), *range(len(page.blocks) - 2, len(page.blocks))}  # first/last 2 blocks
            items: list[tuple[float, str, str, float]] = []
            for i, block in enumerate(page.blocks):
                if i in edge and (is_page_number(block.text) or is_repeated(block.text, repeated)):
                    continue  # header, footer or page number
                kind = self._kind(block, body_size)
                items.append((block.y, kind, block.text, block.size))
            items += [(y, "table", md, 0.0) for y, md in page.tables]
            for _, kind, text, size in sorted(items, key=lambda item: item[0]):  # reading order, top to bottom
                extra = dict(metadata or {})
                if kind == "heading" and size in heading_sizes:
                    extra["level"] = heading_sizes.index(size) + 1
                builder.add(kind, text, page_number=page.number, metadata=extra or None)  # type: ignore[arg-type]

        warnings = []
        if scanned_pages:
            listed = ", ".join(map(str, scanned_pages[:10])) + ("…" if len(scanned_pages) > 10 else "")
            warnings.append(
                f"Page(s) {listed} have almost no text and may be scanned images. "
                "Text in images is not extracted yet (no OCR)."
            )
        return ParsedDocument(
            title=title, file_type="pdf", page_count=page_count, blocks=builder.blocks, warnings=warnings
        )

    @staticmethod
    def _read_page(page: pymupdf.Page) -> _Page:
        tables: list[tuple[float, str]] = []
        table_boxes: list[Rect] = []
        try:
            for table in page.find_tables().tables:
                markdown = markdown_table(table.extract())
                if markdown:
                    tables.append((table.bbox[1], markdown))
                    table_boxes.append(tuple(table.bbox))  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001  (the table finder can fail on odd pages; text still works)
            tables, table_boxes = [], []

        blocks: list[_TextBlock] = []
        char_count = 0
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:  # 0 = text, 1 = image
                continue
            if any(_inside(block["bbox"], box) for box in table_boxes):
                continue
            lines = []
            size = 0.0
            for line in block["lines"]:
                text = "".join(span["text"] for span in line["spans"])
                if text.strip():
                    lines.append(text)
                    size = max([size, *(span["size"] for span in line["spans"] if span["text"].strip())])
            text = clean_inline(" ".join(lines))
            if text:
                char_count += len(text.replace(" ", ""))
                blocks.append(_TextBlock(y=block["bbox"][1], text=text, size=round(size, 1), bottom=block["bbox"][3]))
        char_count += sum(len(md) for _, md in tables)
        return _Page(number=page.number + 1, blocks=_join_wrapped_lines(blocks), tables=tables, char_count=char_count)

    @staticmethod
    def _body_font_size(pages: list[_Page]) -> float:
        """The most common font size, weighted by the amount of text."""
        sizes: Counter[float] = Counter()
        for page in pages:
            for block in page.blocks:
                sizes[block.size] += len(block.text)
        return sizes.most_common(1)[0][0] if sizes else 0.0

    @staticmethod
    def _kind(block: _TextBlock, body_size: float) -> str:
        if body_size and block.size >= body_size * HEADING_SIZE_RATIO and len(block.text) <= MAX_HEADING_CHARS:
            return "heading"
        if looks_like_list_item(block.text):
            return "list"
        return "paragraph"


def _join_wrapped_lines(blocks: list[_TextBlock]) -> list[_TextBlock]:
    """Re-join a paragraph that PyMuPDF returned as one block per visual line.

    A line continues the previous one when the previous line did not end its sentence,
    the font size is the same, the gap is about one line, and the new line does not
    start a list item or a 제N조. Without this, a sentence wrapped over two lines would
    look like two pieces, and the chunker could cut between them.
    """
    joined: list[_TextBlock] = []
    for block in blocks:
        previous = joined[-1] if joined else None
        if (
            previous is not None
            and abs(previous.size - block.size) <= 0.5
            and 0 <= block.y - previous.bottom <= previous.size * 1.2
            and not _SENTENCE_END.search(previous.text)
            and not looks_like_list_item(block.text)
            and not _NEW_PARAGRAPH.match(block.text)
        ):
            previous.text = f"{previous.text} {block.text}"
            previous.bottom = block.bottom
        else:
            joined.append(block)
    return joined


def _inside(inner: Rect, outer: Rect, tolerance: float = 2.0) -> bool:
    x0, y0, x1, y1 = inner
    ox0, oy0, ox1, oy1 = outer
    return x0 >= ox0 - tolerance and y0 >= oy0 - tolerance and x1 <= ox1 + tolerance and y1 <= oy1 + tolerance
