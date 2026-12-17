"""The report as PDF and DOCX. One list of blocks, two writers, so both files say the same.

The disclaimer is at the top, at the bottom and in the footer.
"""

from collections.abc import Sequence
from zoneinfo import ZoneInfo

from apps.lease.ask import FIELD_LABELS, field_values
from apps.lease.money import area, day, won
from apps.lease.schemas import Language, Report, Status, Text
from core.export.report import Block, clean, write_docx, write_pdf

SEOUL = ZoneInfo("Asia/Seoul")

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


def report_blocks(report: Report, language: Language) -> list[Block]:
    def tr(text: Text) -> str:
        return clean(text.en if language == "en" else text.ko)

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
            [s.deal_date.isoformat(), clean(s.name or "-"), f"{s.dong} {s.jibun or ''}".strip(), tr(area(s.area_m2)),
             s.floor or "-", tr(won(s.price))]
            for s in report.valuation.comparables
        ]  # fmt: skip
        blocks += [Block("h1", tr(T["sales"])), Block("table", rows=rows)]

    facts = [[tr(FIELD_LABELS[n]), tr(v)] for n, v in field_values(report).items()]
    blocks += [Block("h1", tr(T["facts"])), Block("table", rows=facts)]
    if report.contract.clauses:
        blocks.append(Block("h2", tr(T["clauses"])))
        for number, clause in enumerate(report.contract.clauses, start=1):
            blocks.append(Block("bullet", clean(f"{number}. {clause.text}")))
            if language == "en" and clause.text_en:
                blocks.append(Block("bullet", clean(f"{number}. {clause.text_en}")))
        if language == "en":
            blocks.append(Block("small", tr(T["translated"])))

    blocks.append(Block("h1", tr(T["next"])))
    blocks += [Block("bullet", tr(step.text)) for step in report.next_steps]
    blocks.append(Block("h2", f"{tr(T['sources'])} ({tr(T['reviewed'])} {tr(day(report.sources_reviewed_on))})"))
    blocks += [Block("bullet", f"{tr(s.title)}: {s.url}") for s in report.sources]
    blocks.append(Block("notice", tr(report.disclaimer)))
    return blocks


def _footer(report: Report, language: Language) -> str:
    return report.disclaimer.en if language == "en" else report.disclaimer.ko


def report_pdf(report: Report, language: Language, pages: Sequence[bytes] = ()) -> bytes:
    """`pages`: the redacted JPEGs, only for a user who saves the report with the contract."""
    return write_pdf(report_blocks(report, language), _footer(report, language), pages)


def report_docx(report: Report, language: Language) -> bytes:
    return write_docx(report_blocks(report, language), _footer(report, language))
