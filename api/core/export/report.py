"""Reports as PDF and DOCX. One list of blocks, two writers, so both files say the same.

PDF: PyMuPDF's Story lays out simple HTML; it brings its own CJK font, so no font file is needed.
"""

import html
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import pymupdf
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

KOREAN_FONT = "맑은 고딕"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
MEDIA = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@dataclass(frozen=True)
class Block:
    kind: Literal["title", "h1", "h2", "text", "small", "notice", "bullet", "table"]
    text: str = ""
    color: str | None = None
    rows: Sequence[Sequence[str]] = ()


def clean(value: str) -> str:
    """Control characters would make an invalid file."""
    return _CONTROL.sub("", value)


# --- PDF ---------------------------------------------------------------------------------------

_CSS = """
body { font-family: sans-serif; font-size: 10px; line-height: 1.5; color: #101828; }
h1 { font-size: 18px; } h2 { font-size: 14px; margin-top: 14px; } h3 { font-size: 11px; margin-top: 10px; }
p { margin: 3px 0; } .small { font-size: 8px; color: #475467; }
.notice { color: #92400e; font-weight: bold; margin: 8px 0; }
td, th { border: 1px solid #d0d5dd; padding: 3px; font-size: 9px; text-align: left; }
"""
_TAGS = {"title": "h1", "h1": "h2", "h2": "h3", "text": "p"}


def _block_html(block: Block) -> str:
    text = html.escape(block.text)
    style = f' style="color: {block.color}"' if block.color else ""
    if block.kind == "table":
        rows = "".join("<tr>" + "".join(f"<td>{html.escape(clean(c))}</td>" for c in row) + "</tr>" for row in block.rows)
        return f"<table>{rows}</table>"
    if block.kind == "bullet":
        return f'<p style="margin-left: 12px">• {text}</p>'
    if block.kind in ("small", "notice"):
        return f'<p class="{block.kind}">{text}</p>'
    tag = _TAGS[block.kind]
    return f"<{tag}{style}>{text}</{tag}>"


def write_pdf(blocks: Sequence[Block], footer: str, pages: Sequence[bytes] = ()) -> bytes:
    """`footer`: on every page. `pages`: pictures that are added at the end, one per page."""
    body = "".join(_block_html(b) for b in blocks)
    story = pymupdf.Story(html=f"<body>{body}</body>", user_css=_CSS)
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    media = pymupdf.paper_rect("a4")
    more = 1
    while more:
        device = writer.begin_page(media)
        more, _ = story.place(media + (48, 44, -48, -56))
        story.draw(device)
        writer.end_page()
    writer.close()

    with pymupdf.open(stream=out.getvalue(), filetype="pdf") as doc:
        for image in pages:
            page = doc.new_page(width=media.width, height=media.height)
            page.insert_image(media + (36, 36, -36, -56), stream=image)
        for number, page in enumerate(doc, start=1):
            page.insert_htmlbox(
                pymupdf.Rect(48, media.height - 46, media.width - 48, media.height - 14),
                f'<p style="font-size: 7px; color: #475467">{html.escape(footer)} ({number}/{doc.page_count})</p>',
            )
        doc.set_metadata({"title": blocks[0].text, "producer": "AI Workspace"})
        doc.subset_fonts()  # without this, every file carries megabytes of CJK glyphs
        return bytes(doc.tobytes(garbage=4, deflate=True))


# --- DOCX --------------------------------------------------------------------------------------


def _font(style: Any, size: float) -> None:
    style.font.name = KOREAN_FONT
    style.font.size = Pt(size)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), KOREAN_FONT)


def write_docx(blocks: Sequence[Block], footer: str) -> bytes:
    doc = Document()
    for name, size in (("Normal", 10), ("Title", 18), ("Heading 1", 13), ("Heading 2", 11), ("List Bullet", 10)):
        _font(doc.styles[name], size)
    for block in blocks:
        if block.kind in ("title", "h1", "h2"):
            heading = doc.add_heading(level={"title": 0, "h1": 1, "h2": 2}[block.kind])
            run = heading.add_run(block.text)
            if block.color:
                run.font.color.rgb = RGBColor.from_string(block.color[1:].upper())
        elif block.kind == "table":
            if not block.rows:
                continue
            table = doc.add_table(rows=0, cols=len(block.rows[0]), style="Table Grid")
            for row in block.rows:
                for cell, value in zip(table.add_row().cells, row, strict=True):
                    cell.text = clean(value)
        elif block.kind == "bullet":
            doc.add_paragraph(block.text, style="List Bullet")
        else:
            run = doc.add_paragraph().add_run(block.text)
            run.bold = block.kind == "notice"
            if block.kind == "small":
                run.font.size = Pt(8)
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(2)
    section.footer.paragraphs[0].add_run(footer).font.size = Pt(8)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
