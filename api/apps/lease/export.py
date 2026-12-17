"""The report as PDF and DOCX. One list of blocks, two writers, so both files say the same.

The disclaimer is at the top, at the bottom and (PDF) in the footer of every page.
PDF: PyMuPDF's Story lays out simple HTML; it brings its own CJK font, so no font file is needed.
"""

import html
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pymupdf
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from apps.lease.ask import FIELD_LABELS, field_values
from apps.lease.money import area, day, won
from apps.lease.schemas import Language, Report, Status, Text

KOREAN_FONT = "맑은 고딕"
SEOUL = ZoneInfo("Asia/Seoul")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

STATUS: dict[Status, Text] = {
    "high": Text(ko="위험", en="High risk (위험)"),
    "caution": Text(ko="주의", en="Caution (주의)"),
    "unknown": Text(ko="확인 필요", en="Not checked (확인 필요)"),
    "ok": Text(ko="특이사항 없음", en="Nothing found (특이사항 없음)"),
}
COLORS: dict[Status, str] = {"high": "#b42318", "caution": "#92400e", "unknown": "#475467", "ok": "#166534"}
T: dict[str, Text] = {
    "title": Text(ko="임대차 계약서 위험 분석 보고서", en="Lease contract risk report (임대차 계약서 위험 분석)"),
    "created": Text(ko="작성일", en="Created"),
    "overall": Text(ko="종합 결과", en="Overall result"),
    "checks": Text(ko="검사 결과", en="Results"),
    "why": Text(ko="왜 중요한가요?", en="Why it matters:"),
    "todo": Text(ko="할 일", en="What to do"),
    "sources": Text(ko="근거", en="Sources"),
    "sales": Text(ko="비교한 실거래", en="Comparable sales (실거래)"),
    "facts": Text(ko="계약서에서 읽은 내용 (사용자가 확인)", en="Facts read from the contract (checked by the user)"),
    "clauses": Text(ko="특약사항", en="Special clauses (특약사항)"),
    "next": Text(ko="다음에 할 일", en="Next steps"),
    "reviewed": Text(ko="법률·제도 내용 확인일", en="Legal sources last checked on"),
    "translated": Text(ko="", en="Machine translation; the Korean text is binding."),
}
SALES_HEAD = {
    "ko": ["거래일", "건물", "지번", "전용면적", "층", "가격"],
    "en": ["Date", "Building", "Lot (지번)", "Area", "Floor", "Price"],
}


@dataclass(frozen=True)
class Block:
    kind: Literal["title", "h1", "h2", "text", "small", "notice", "bullet", "table"]
    text: str = ""
    color: str | None = None
    rows: Sequence[Sequence[str]] = ()


def _clean(value: str) -> str:
    return _CONTROL.sub("", value)


def report_blocks(report: Report, language: Language) -> list[Block]:
    def tr(text: Text) -> str:
        return _clean(text.en if language == "en" else text.ko)

    titles = {s.id: s for s in report.sources}
    blocks = [
        Block("title", tr(T["title"])),
        Block("notice", tr(report.disclaimer)),
        Block("small", f"{tr(T['created'])}: {report.created_at.astimezone(SEOUL):%Y-%m-%d %H:%M} (KST)"),
        Block("h1", f"{tr(T['overall'])}: {tr(STATUS[report.overall])}", COLORS[report.overall]),
        Block("text", tr(report.summary)),
        Block("h1", tr(T["checks"])),
    ]
    for check in report.checks:
        blocks.append(Block("h2", f"[{tr(STATUS[check.status])}] {tr(check.title)}", COLORS[check.status]))
        blocks.append(Block("text", tr(check.finding)))
        for e in check.evidence:
            page = "" if not e.page else f" (page {e.page})" if language == "en" else f" ({e.page}쪽)"
            blocks.append(Block("bullet", f"{tr(e.label)}: {tr(e.value)}{page}"))
        if check.explanation:
            blocks.append(Block("text", tr(check.explanation)))
        blocks.append(Block("text", f"{tr(T['why'])} {tr(check.why)}"))
        blocks.append(Block("text", f"{tr(T['todo'])}: {tr(check.action)}"))
        names = "; ".join(tr(titles[s].title) for s in check.sources if s in titles)
        if names:
            blocks.append(Block("small", f"{tr(T['sources'])}: {names}"))

    if report.valuation.comparables:
        rows = [SALES_HEAD[language]] + [
            [s.deal_date.isoformat(), _clean(s.name or "-"), f"{s.dong} {s.jibun or ''}".strip(), tr(area(s.area_m2)),
             s.floor or "-", tr(won(s.price))]
            for s in report.valuation.comparables
        ]  # fmt: skip
        blocks += [Block("h1", tr(T["sales"])), Block("table", rows=rows)]

    facts = [[tr(FIELD_LABELS[n]), tr(v)] for n, v in field_values(report).items()]
    blocks += [Block("h1", tr(T["facts"])), Block("table", rows=facts)]
    if report.contract.clauses:
        blocks.append(Block("h2", tr(T["clauses"])))
        for number, clause in enumerate(report.contract.clauses, start=1):
            blocks.append(Block("bullet", _clean(f"{number}. {clause.text}")))
            if language == "en" and clause.text_en:
                blocks.append(Block("bullet", _clean(f"{number}. {clause.text_en}")))
        if language == "en":
            blocks.append(Block("small", tr(T["translated"])))

    blocks.append(Block("h1", tr(T["next"])))
    blocks += [Block("bullet", tr(step.text)) for step in report.next_steps]
    blocks.append(Block("h2", f"{tr(T['sources'])} ({tr(T['reviewed'])} {tr(day(report.sources_reviewed_on))})"))
    blocks += [Block("bullet", f"{tr(s.title)}: {s.url}") for s in report.sources]
    blocks.append(Block("notice", tr(report.disclaimer)))
    return blocks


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
        rows = "".join("<tr>" + "".join(f"<td>{html.escape(_clean(c))}</td>" for c in row) + "</tr>" for row in block.rows)
        return f"<table>{rows}</table>"
    if block.kind == "bullet":
        return f'<p style="margin-left: 12px">• {text}</p>'
    if block.kind in ("small", "notice"):
        return f'<p class="{block.kind}">{text}</p>'
    tag = _TAGS[block.kind]
    return f"<{tag}{style}>{text}</{tag}>"


def report_pdf(report: Report, language: Language, pages: Sequence[bytes] = ()) -> bytes:
    """`pages`: the redacted JPEGs, only for a user who saves the report with the contract."""
    body = "".join(_block_html(b) for b in report_blocks(report, language))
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
        disclaimer = report.disclaimer.en if language == "en" else report.disclaimer.ko
        for number, page in enumerate(doc, start=1):
            page.insert_htmlbox(
                pymupdf.Rect(48, media.height - 46, media.width - 48, media.height - 14),
                f'<p style="font-size: 7px; color: #475467">{html.escape(disclaimer)} ({number}/{doc.page_count})</p>',
            )
        doc.set_metadata({"title": report_blocks(report, language)[0].text, "producer": "AI Workspace"})
        doc.subset_fonts()  # without this, every file carries megabytes of CJK glyphs
        return bytes(doc.tobytes(garbage=4, deflate=True))


# --- DOCX --------------------------------------------------------------------------------------


def _font(style: Any, size: float) -> None:
    style.font.name = KOREAN_FONT
    style.font.size = Pt(size)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), KOREAN_FONT)


def report_docx(report: Report, language: Language) -> bytes:
    doc = Document()
    for name, size in (("Normal", 10), ("Title", 18), ("Heading 1", 13), ("Heading 2", 11), ("List Bullet", 10)):
        _font(doc.styles[name], size)
    for block in report_blocks(report, language):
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
                    cell.text = _clean(value)
        elif block.kind == "bullet":
            doc.add_paragraph(block.text, style="List Bullet")
        else:
            run = doc.add_paragraph().add_run(block.text)
            run.bold = block.kind == "notice"
            if block.kind == "small":
                run.font.size = Pt(8)
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(2)
    disclaimer = report.disclaimer.en if language == "en" else report.disclaimer.ko
    section.footer.paragraphs[0].add_run(disclaimer).font.size = Pt(8)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
