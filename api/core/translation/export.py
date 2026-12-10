"""Downloads of a translation: Markdown and DOCX, both with the disclaimer inside the file.

DOCX is built with python-docx (already used by the DOCX parser and the agent's report export):
title, disclaimer (also in the footer of every page), headings, paragraphs, list items and real
Word tables with the same rows and columns as the original.
"""

import io
from collections.abc import Sequence

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from core.translation.languages import TargetLanguage
from core.translation.models import TranslatedBlock
from core.translation.structure import parse_table

REVIEW_NOTE = "[Review: this block may not match the original. Check the Korean text.]"
MISSING_NOTE = "[Not translated. See the Korean original.]"
KOREAN_FONT = "맑은 고딕"  # Korean article labels "(제10조)" stay readable in Word


def _text(block: TranslatedBlock) -> str:
    return block.text if block.status != "failed" else MISSING_NOTE


def _review_note(block: TranslatedBlock) -> str:
    if block.missing_numbers:
        return f"{REVIEW_NOTE} Numbers to check: {', '.join(block.missing_numbers)}"
    return REVIEW_NOTE


def to_markdown(title: str, blocks: Sequence[TranslatedBlock], language: TargetLanguage) -> str:
    parts = [f"# {title} ({language.name})", f"> **{language.disclaimer}**"]
    for block in blocks:
        text = _text(block)
        if block.type == "heading":
            parts.append(f"## {text}")
        else:
            parts.append(text)
        if block.status == "flagged":
            parts.append(f"> ⚠️ {_review_note(block)}")
    parts.append(f"---\n\n*{language.disclaimer}*")
    return "\n\n".join(parts) + "\n"


def to_docx(title: str, blocks: Sequence[TranslatedBlock], language: TargetLanguage) -> bytes:
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), KOREAN_FONT)

    doc.add_heading(f"{title} ({language.name})", level=0)
    notice = doc.add_paragraph()
    run = notice.add_run(language.disclaimer)
    run.bold = True
    run.font.color.rgb = RGBColor(0xB4, 0x23, 0x18)

    footer = doc.sections[0].footer.paragraphs[0]
    footer.text = language.disclaimer
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for footer_run in footer.runs:
        footer_run.font.size = Pt(8)

    for block in blocks:
        text = _text(block)
        if block.type == "heading":
            doc.add_heading(text, level=2)
        elif block.type == "table" and block.status != "failed":
            rows = parse_table(text)
            if rows:
                width = max(len(r) for r in rows)
                table = doc.add_table(rows=len(rows), cols=width)
                table.style = "Table Grid"
                for i, row in enumerate(rows):
                    for j in range(width):
                        table.cell(i, j).text = row[j] if j < len(row) else ""
                        if i == 0:
                            for r in table.cell(i, j).paragraphs[0].runs:
                                r.bold = True
        else:
            paragraph = doc.add_paragraph(text)
            if block.type == "list":
                paragraph.paragraph_format.left_indent = Pt(18)
        if block.status == "flagged":
            note = doc.add_paragraph().add_run(f"⚠ {_review_note(block)}")
            note.italic = True
            note.font.color.rgb = RGBColor(0xB4, 0x5F, 0x06)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
