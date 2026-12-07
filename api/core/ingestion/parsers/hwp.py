"""HWP 5.x (binary, Hangul Word Processor) with olefile: a minimal extractor.

Why not pyhwp: it works on Python 3.12 only after installing an undeclared
dependency (`six`), it outputs tables as "<표>" placeholders, and it is AGPL.

How an HWP 5 file is built:
  - It is an OLE compound file (like old .doc), i.e. a mini file system of "streams".
  - FileHeader: signature + flags (bit 0 compressed, bit 1 password, bit 2 distribution).
  - BodyText/Section0, Section1, ...: the text, raw-deflate compressed if the flag is set.
  - Each section is a list of RECORDS: a 4-byte header (tag id, nesting level, size)
    followed by data. We use:
        PARA_TEXT   (67): the paragraph's characters, UTF-16LE with inline control codes
        CTRL_HEADER (71): starts a control (table 'tbl ', header 'head', footer 'foot', ...)
        LIST_HEADER (72): starts a table cell (carries its column/row number)
        TABLE       (77): table size (rows, columns)
    The nesting level tells us which control a paragraph belongs to.
  - PrvText: a plain-text preview, used as a fallback.

Headings: HWP files rarely use real heading styles, so a heading is a short line with
a clearly bigger font than the body (CHAR_SHAPE sizes from DocInfo) or a numbered title.
Bold alone is NOT used: cover-page labels ("과목명", "담당교수") are bold and short too.

Known limits: no images/equations, merged table cells are shown once (spanned cells stay empty),
nested tables are flattened into the parent cell.
"""

import io
import re
import struct
import zlib
from collections import Counter
from dataclasses import dataclass, field

import olefile

from core.ingestion.base import BlockBuilder
from core.ingestion.cleanup import clean_inline, looks_like_heading, looks_like_list_item, markdown_table
from core.ingestion.errors import EncryptedDocumentError, ParseError
from core.ingestion.models import FileType, ParsedDocument

TAG_PARA_TEXT = 67
TAG_PARA_CHAR_SHAPE = 68  # which character shape (font size, bold, ...) a paragraph uses
TAG_CTRL_HEADER = 71
TAG_LIST_HEADER = 72
TAG_TABLE = 77
TAG_CHAR_SHAPE = 21  # in DocInfo: one record per character shape

HEADING_SIZE_RATIO = 1.2  # font this much bigger than the body = heading (same rule as the PDF parser)
MAX_HEADING_CHARS = 60

FLAG_COMPRESSED = 0x1
FLAG_PASSWORD = 0x2
FLAG_DISTRIBUTION = 0x4

SKIPPED_CONTROLS = {"head", "foot"}  # page headers/footers repeat on every page

# Control characters inside PARA_TEXT (codes 0-31):
# "char" controls take 1 UTF-16 unit; inline and extended controls take 8 units.
_CHAR_CONTROLS = {0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31}
_CHAR_REPLACEMENT = {10: "\n", 24: "-", 30: " ", 31: " "}


@dataclass
class _Table:
    level: int  # nesting level of the 'tbl ' control
    rows: int = 0
    cols: int = 0
    cells: list[tuple[int | None, int | None, list[str]]] = field(default_factory=list)

    def add_cell(self, row: int | None, col: int | None) -> None:
        self.cells.append((row, col, []))

    def add_text(self, text: str) -> None:
        if not self.cells:
            self.add_cell(None, None)
        self.cells[-1][2].append(text)

    def to_markdown(self) -> str:
        rows, cols = self.rows, self.cols
        positions_ok = rows > 0 and cols > 0 and all(
            r is not None and c is not None and r < rows and c < cols for r, c, _ in self.cells
        )
        if not positions_ok:  # unknown layout: one cell per row
            return markdown_table([[" ".join(parts)] for _, _, parts in self.cells])
        grid: list[list[str]] = [[""] * cols for _ in range(rows)]
        for r, c, parts in self.cells:
            grid[r][c] = " ".join(p for p in parts if p)  # type: ignore[index]
        return markdown_table(grid)


@dataclass
class _Item:
    """A top-level paragraph line (with its font size) or a finished table, in document order."""

    kind: str  # "para" | "table"
    text: str
    size: float | None = None


class HwpParser:
    file_type: FileType = "hwp"

    def parse(self, data: bytes, title: str) -> ParsedDocument:
        try:
            ole = olefile.OleFileIO(io.BytesIO(data))
        except OSError as exc:
            raise ParseError("This HWP file is damaged and could not be opened.") from exc
        with ole:
            flags = self._flags(ole)
            if flags & (FLAG_PASSWORD | FLAG_DISTRIBUTION):
                raise EncryptedDocumentError(
                    "This HWP file is password-protected or a distribution (배포용) document, "
                    "so its text can't be read. Save an unprotected copy and upload that."
                )
            builder = BlockBuilder()
            warnings: list[str] = []
            compressed = bool(flags & FLAG_COMPRESSED)
            try:
                sizes = self._char_shape_sizes(ole, compressed=compressed)
                items: list[_Item] = []
                for section in self._sections(ole, compressed=compressed):
                    self._parse_section(section, items, sizes)
                self._emit(items, builder)
            except (zlib.error, struct.error, IndexError, ValueError):
                builder = BlockBuilder()  # throw away partial results, use the preview instead
            if not builder.blocks:
                preview = self._preview_text(ole)
                if preview:
                    warnings.append("Only the preview text could be read from this HWP file (no tables or layout).")
                    for paragraph in preview.split("\n"):
                        builder.add("paragraph", paragraph)
        return ParsedDocument(title=title, file_type="hwp", blocks=builder.blocks, warnings=warnings)

    # --- streams --------------------------------------------------------------

    @staticmethod
    def _flags(ole: olefile.OleFileIO) -> int:
        header = ole.openstream("FileHeader").read()
        if len(header) < 40:
            raise ParseError("This HWP file has an invalid header.")
        return int(struct.unpack_from("<I", header, 36)[0])

    @staticmethod
    def _sections(ole: olefile.OleFileIO, *, compressed: bool) -> list[bytes]:
        names = sorted(
            ("/".join(entry) for entry in ole.listdir() if entry[0] == "BodyText"),
            key=lambda name: int(name.rsplit("Section", 1)[-1] or 0),
        )
        sections = []
        for name in names:
            raw = ole.openstream(name).read()
            sections.append(zlib.decompress(raw, -15) if compressed else raw)  # raw deflate, no zlib header
        return sections

    @classmethod
    def _char_shape_sizes(cls, ole: olefile.OleFileIO, *, compressed: bool) -> list[float]:
        """Font size (pt) of every character shape in DocInfo, by id.

        CHAR_SHAPE layout: 7 font ids (14 bytes), 4 x 7 bytes of ratios/spacing/sizes/offsets
        (28 bytes), then the base size as INT32 in 1/100 pt at byte 42.
        """
        if not ole.exists("DocInfo"):
            return []
        raw = ole.openstream("DocInfo").read()
        info = zlib.decompress(raw, -15) if compressed else raw
        return [
            struct.unpack_from("<i", payload, 42)[0] / 100
            for tag, _, payload in cls._records(info)
            if tag == TAG_CHAR_SHAPE and len(payload) >= 46
        ]

    @staticmethod
    def _preview_text(ole: olefile.OleFileIO) -> str:
        if not ole.exists("PrvText"):
            return ""
        return str(ole.openstream("PrvText").read().decode("utf-16le", errors="ignore")).replace("\r", "\n")

    # --- records --------------------------------------------------------------

    @staticmethod
    def _records(data: bytes) -> list[tuple[int, int, bytes]]:
        records = []
        pos = 0
        while pos + 4 <= len(data):
            header = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            tag, level, size = header & 0x3FF, (header >> 10) & 0x3FF, (header >> 20) & 0xFFF
            if size == 0xFFF:  # large record: real size follows
                size = struct.unpack_from("<I", data, pos)[0]
                pos += 4
            records.append((tag, level, data[pos : pos + size]))
            pos += size
        return records

    def _parse_section(self, data: bytes, items: list[_Item], sizes: list[float]) -> None:
        # Stack of open controls: (level, control id, table or None).
        controls: list[tuple[int, str, _Table | None]] = []

        def close_controls(level: int) -> None:
            # A record at `level` closes every control opened at the same or a deeper level.
            while controls and controls[-1][0] >= level:
                _, _, table = controls.pop()
                if table is None:
                    continue
                parent = next((t for _, _, t in reversed(controls) if t is not None), None)
                if parent is not None:  # nested table: flatten its text into the parent cell
                    parent.add_text(" / ".join(" ".join(p) for _, _, p in table.cells))
                elif not any(cid in SKIPPED_CONTROLS for _, cid, _ in controls):
                    filled = [" ".join(p for p in parts if p) for _, _, parts in table.cells if any(parts)]
                    if len(filled) == 1:  # a one-cell "table" is just a framed text box
                        items.append(_Item("para", filled[0]))
                    else:
                        items.append(_Item("table", table.to_markdown()))

        records = self._records(data)
        for index, (tag, level, payload) in enumerate(records):
            close_controls(level)
            if tag == TAG_CTRL_HEADER and len(payload) >= 4:
                ctrl_id = payload[:4][::-1].decode("latin-1")  # stored as a reversed 4-char code
                controls.append((level, ctrl_id, _Table(level) if ctrl_id == "tbl " else None))
            elif tag == TAG_TABLE and controls and controls[-1][2] is not None and len(payload) >= 8:
                table = controls[-1][2]
                table.rows, table.cols = struct.unpack_from("<HH", payload, 4)
            elif tag == TAG_LIST_HEADER:
                table = controls[-1][2] if controls else None
                if table is not None and level == table.level + 1:
                    col, row = struct.unpack_from("<HH", payload, 8) if len(payload) >= 12 else (None, None)
                    table.add_cell(row, col)
            elif tag == TAG_PARA_TEXT:
                size = self._paragraph_size(records, index, sizes)
                self._add_text(_decode_para_text(payload), size, controls, items)
        close_controls(0)

    @staticmethod
    def _paragraph_size(records: list[tuple[int, int, bytes]], index: int, sizes: list[float]) -> float | None:
        """The font size of the paragraph whose PARA_TEXT is records[index].

        PARA_CHAR_SHAPE follows PARA_TEXT at the same level: pairs of (position, shape id).
        We use the shape at position 0 (the start of the paragraph).
        """
        level = records[index][1]
        for tag, rec_level, payload in records[index + 1 : index + 4]:
            if rec_level != level:
                break
            if tag == TAG_PARA_CHAR_SHAPE and len(payload) >= 8:
                shape_id = struct.unpack_from("<I", payload, 4)[0]
                return sizes[shape_id] if shape_id < len(sizes) else None
        return None

    @staticmethod
    def _add_text(
        text: str, size: float | None, controls: list[tuple[int, str, _Table | None]], items: list[_Item]
    ) -> None:
        if any(cid in SKIPPED_CONTROLS for _, cid, _ in controls):
            return
        table = next((t for _, _, t in reversed(controls) if t is not None), None)
        if table is not None:
            table.add_text(clean_inline(text))
            return
        for line in text.split("\n"):
            line = clean_inline(line)
            if line:
                items.append(_Item("para", line, size))

    @staticmethod
    def _emit(items: list[_Item], builder: BlockBuilder) -> None:
        """Decide headings now that the body font size of the whole document is known.

        Heading = a short line whose font is clearly bigger than the body text (like the
        PDF parser), or a numbered title ("01 서론", "Ⅰ. 개요", "제1장"). Bigger font =
        higher level. Consecutive lines of the same heading size are one heading
        (a title written over two lines).
        """
        # Lines with no letters or digits (a lone "●") are dropped anyway; ignore them here so
        # they do not split a two-line title.
        items = [i for i in items if i.kind == "table" or re.search(r"\w", i.text)]
        weights: Counter[float] = Counter()
        for item in items:
            if item.kind == "para" and item.size:
                weights[item.size] += len(item.text)
        body = weights.most_common(1)[0][0] if weights else 0.0

        def is_big(item: _Item) -> bool:
            return bool(body and item.size and item.size >= body * HEADING_SIZE_RATIO and len(item.text) <= MAX_HEADING_CHARS)

        heading_sizes = sorted({i.size for i in items if i.kind == "para" and is_big(i) and i.size}, reverse=True)
        previous_big: float | None = None
        for item in items:
            if item.kind == "table":
                builder.add("table", item.text)
                previous_big = None
                continue
            if is_big(item) and item.size:
                last = builder.blocks[-1] if builder.blocks else None
                if previous_big == item.size and last is not None and last.type == "heading":
                    last.text = f"{last.text} {item.text}"  # second line of the same title
                    builder.section_title = last.text
                else:
                    builder.add("heading", item.text, metadata={"level": heading_sizes.index(item.size) + 1})
                previous_big = item.size
                continue
            previous_big = None
            if looks_like_heading(item.text):
                builder.add("heading", item.text, metadata={"level": len(heading_sizes) + 1})
            elif looks_like_list_item(item.text):
                builder.add("list", item.text)
            else:
                builder.add("paragraph", item.text)


def _decode_para_text(payload: bytes) -> str:
    """UTF-16LE text with control codes; inline/extended controls are 8 units long."""
    units = struct.unpack(f"<{len(payload) // 2}H", payload[: len(payload) // 2 * 2])
    out: list[str] = []
    i = 0
    while i < len(units):
        code = units[i]
        if code >= 32:
            out.append(chr(code))
            i += 1
        elif code in _CHAR_CONTROLS:
            out.append(_CHAR_REPLACEMENT.get(code, ""))
            i += 1
        else:
            if code == 9:  # tab is an inline control
                out.append(" ")
            i += 8
    # Surrogate pairs (rare characters) arrive as two units: recombine them.
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", errors="ignore")
