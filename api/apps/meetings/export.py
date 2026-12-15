"""The minutes as Word file (회의록 template) and as plain text for an email."""

import io
import re
from collections.abc import Sequence
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from apps.meetings.content import LABELS, MeetingContent, action_text, next_meeting_text

KOREAN_FONT = "맑은 고딕"  # Malgun Gothic; Word on a Mac replaces it with its own Korean font
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # not allowed in the XML of a .docx

TEXT: dict[str, dict[str, str]] = {
    "ko": {"title": "회의록", "name": "회의명", "note": "AI가 녹음을 듣고 작성한 초안입니다. 중요한 내용은 확인하세요.",
           "no": "번호"},
    "en": {"title": "Meeting Minutes", "name": "Meeting",
           "note": "Drafted by AI from the recording. Please check important points.", "no": "No."},
}


def _font(style: Any, size: float) -> None:
    style.font.name = KOREAN_FONT
    style.font.size = Pt(size)
    # Word picks the font for Hangul from "eastAsia"; without it Korean text falls back to another font.
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), KOREAN_FONT)


def _fill(cell: Any, text: str, *, header: bool = False) -> None:
    paragraph = cell.paragraphs[0]
    run = paragraph.add_run(CONTROL.sub("", text))
    run.bold = header
    if header:
        shade = OxmlElement("w:shd")
        for key, value in (("w:val", "clear"), ("w:color", "auto"), ("w:fill", "F2F2F2")):
            shade.set(qn(key), value)
        cell._tc.get_or_add_tcPr().append(shade)


def minutes_docx(content: MeetingContent) -> bytes:
    t, m, language = LABELS[content.language], content.minutes, content.language
    words = TEXT[language]
    doc = Document()
    _font(doc.styles["Normal"], 10.5)
    _font(doc.styles["Title"], 20)
    _font(doc.styles["Heading 1"], 13)
    _font(doc.styles["List Bullet"], 10.5)

    doc.add_heading(words["title"], level=0)
    facts = doc.add_table(rows=0, cols=2, style="Table Grid")
    for label, value in (
        (words["name"], content.title), (t["date"], content.meeting_date.isoformat()),
        (t["attendees"], ", ".join(m.attendees) or t["none"]),
    ):
        cells = facts.add_row().cells
        _fill(cells[0], label, header=True)
        _fill(cells[1], value)
        cells[0].width, cells[1].width = Cm(3), Cm(13)

    def section(number: int, label: str) -> None:
        doc.add_heading(f"{number}. {t[label]}", level=1)

    def bullets(lines: Sequence[str]) -> None:
        for line in lines:
            doc.add_paragraph(CONTROL.sub("", line), style="List Bullet")
        if not lines:
            doc.add_paragraph(t["none"])

    section(1, "overview")
    doc.add_paragraph(CONTROL.sub("", m.overview) or t["none"])
    section(2, "agenda")
    bullets(m.agenda)
    section(3, "discussion")
    for topic in m.discussion:
        doc.add_paragraph().add_run(CONTROL.sub("", topic.topic)).bold = True
        if topic.points:
            bullets(topic.points)
    if not m.discussion:
        doc.add_paragraph(t["none"])
    section(4, "decisions")
    bullets([d.text for d in m.decisions])
    section(5, "actions")
    if content.actions:
        table = doc.add_table(rows=1, cols=5, style="Table Grid")
        widths = (1.2, 2.8, 7.2, 2.8, 2.0)
        for cell, label in zip(table.rows[0].cells, (words["no"], t["owner"], t["task"], t["due"], t["status"]), strict=True):
            _fill(cell, label, header=True)
        for n, action in enumerate(content.actions, start=1):
            due = action.due_date.isoformat() if action.due_date else t["undecided"]
            values = (str(n), action.owner or t["undecided"], action.task, due, t["done"] if action.done else t["open"])
            for cell, value in zip(table.add_row().cells, values, strict=True):
                _fill(cell, value)
        for row in table.rows:
            for cell, width in zip(row.cells, widths, strict=True):
                cell.width = Cm(width)
    else:
        doc.add_paragraph(t["none"])
    section(6, "next")
    doc.add_paragraph(CONTROL.sub("", next_meeting_text(m)) or t["none"])
    doc.add_paragraph().add_run(words["note"]).italic = True

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def minutes_email(content: MeetingContent) -> tuple[str, str]:
    """(subject, plain text body). The user sees and can edit both before anything is sent."""
    t, m, language = LABELS[content.language], content.minutes, content.language
    parts = [f"{t['date']}: {content.meeting_date.isoformat()}"]
    if m.attendees:
        parts[0] += f"\n{t['attendees']}: {', '.join(m.attendees)}"
    for label, lines in (
        ("overview", [m.overview] if m.overview else []),
        ("decisions", [f"- {d.text}" for d in m.decisions]),
        ("actions", [f"- {action_text(a, language)}" for a in content.actions]),
        ("next", [x for x in [next_meeting_text(m)] if x]),
    ):
        if lines:
            parts.append(f"■ {t[label]}\n" + "\n".join(lines))
    subject = f"[{TEXT[language]['title']}] {content.title} ({content.meeting_date.isoformat()})"
    return subject[:200], "\n\n".join(parts)[:20_000]
