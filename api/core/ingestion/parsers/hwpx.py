"""HWPX (the newer, XML-based Hangul format) with lxml.

An HWPX file is a ZIP (like DOCX):
  mimetype                 "application/hwp+zip"
  Contents/content.hpf     package manifest; its <spine> lists the sections in order
  Contents/header.xml      styles (we read style names to find headings)
  Contents/section0.xml... the body: <hp:p> paragraphs with <hp:run><hp:t>text</hp:t>,
                           tables as <hp:tbl><hp:tr><hp:tc>...<hp:p>...
"""

import io
import re
import zipfile

from lxml import etree

from core.ingestion.base import BlockBuilder
from core.ingestion.cleanup import clean_inline, looks_like_heading, looks_like_list_item, markdown_table
from core.ingestion.errors import ParseError
from core.ingestion.models import FileType, ParsedDocument

# Safe XML parsing: no external entities, no network (protects against XXE attacks).
_XML = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)
HEADING_STYLE_PREFIXES = ("개요", "제목", "heading", "title", "outline")
SKIPPED = {"header", "footer"}  # page headers/footers


def _local(element: etree._Element) -> str:
    """Tag name without namespace: '{http://...}p' -> 'p'."""
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


class HwpxParser:
    file_type: FileType = "hwpx"

    def parse(self, data: bytes, title: str) -> ParsedDocument:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                styles = self._heading_styles(zf)
                builder = BlockBuilder()
                for name in self._section_names(zf):
                    root = etree.fromstring(zf.read(name), _XML)
                    for paragraph in root:
                        if _local(paragraph) == "p":
                            self._paragraph(paragraph, styles, builder)
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as exc:
            raise ParseError("This HWPX file is damaged and could not be opened.") from exc
        return ParsedDocument(title=title, file_type="hwpx", blocks=builder.blocks)

    @staticmethod
    def _section_names(zf: zipfile.ZipFile) -> list[str]:
        """Section order from content.hpf's spine; fall back to section0, section1, ..."""
        names = set(zf.namelist())
        if "Contents/content.hpf" in names:
            manifest = etree.fromstring(zf.read("Contents/content.hpf"), _XML)
            hrefs = {
                item.get("id"): item.get("href")
                for item in manifest.iter()
                if _local(item) == "item" and item.get("href")
            }
            ordered = []
            for ref in manifest.iter():
                if _local(ref) == "itemref":
                    href = hrefs.get(ref.get("idref"))
                    if href and re.search(r"section\d+\.xml$", href):
                        path = href if href.startswith("Contents/") else f"Contents/{href}"
                        if path in names:
                            ordered.append(path)
            if ordered:
                return ordered
        sections = [n for n in names if re.fullmatch(r"Contents/section\d+\.xml", n)]
        return sorted(sections, key=lambda n: int(re.findall(r"\d+", n)[-1]))

    @staticmethod
    def _heading_styles(zf: zipfile.ZipFile) -> dict[str, int]:
        """Style id -> heading level, for styles named like headings ('개요 1', '제목', 'Heading 2')."""
        if "Contents/header.xml" not in zf.namelist():
            return {}
        header = etree.fromstring(zf.read("Contents/header.xml"), _XML)
        levels: dict[str, int] = {}
        for style in header.iter():
            if _local(style) != "style":
                continue
            name = (style.get("name", "") + " " + style.get("engName", "")).strip().lower()
            if name.startswith(HEADING_STYLE_PREFIXES):
                number = re.search(r"(\d+)", name)
                levels[style.get("id", "")] = int(number.group(1)) if number else 1
        return levels

    def _paragraph(self, paragraph: etree._Element, heading_styles: dict[str, int], builder: BlockBuilder) -> None:
        """A top-level <hp:p>: its own text, plus any tables inside its runs (in order)."""
        texts: list[str] = []
        for element in paragraph.iter():
            name = _local(element)
            if name in SKIPPED or name == "tbl":
                continue
            if name == "t" and not self._inside(element, paragraph, {"tbl", *SKIPPED}):
                texts.append("".join(element.itertext()))
        text = clean_inline("".join(texts))
        if text:
            style_level = heading_styles.get(paragraph.get("styleIDRef", ""))
            if style_level is not None or looks_like_heading(text):
                builder.add("heading", text, metadata={"level": style_level or 1})
            elif looks_like_list_item(text):
                builder.add("list", text)
            else:
                builder.add("paragraph", text)
        for table in paragraph.iter():
            if _local(table) == "tbl" and not self._inside(table, paragraph, {"tbl", *SKIPPED}):
                builder.add("table", self._table(table))

    @staticmethod
    def _inside(element: etree._Element, stop: etree._Element, names: set[str]) -> bool:
        """True if an ancestor between `element` and `stop` has one of `names`."""
        parent = element.getparent()
        while parent is not None and parent is not stop:
            if _local(parent) in names:
                return True
            parent = parent.getparent()
        return False

    @staticmethod
    def _table(table: etree._Element) -> str:
        rows = []
        for row in table:
            if _local(row) != "tr":
                continue
            cells = []
            for cell in row:
                if _local(cell) == "tc":
                    # Nested tables are flattened into the cell's text.
                    cells.append(" ".join("".join(t.itertext()) for t in cell.iter() if _local(t) == "t"))
            rows.append(cells)
        return markdown_table(rows)
