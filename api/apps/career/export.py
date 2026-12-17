"""The job seeker's report as PDF and DOCX, in the same order as the page."""

from zoneinfo import ZoneInfo

from apps.career.schemas import CareerReport
from core.career.blocks import evidence_text, match_blocks, portfolio_blocks, question_blocks, translator
from core.career.schemas import Language, Text
from core.export.report import Block, clean, write_docx, write_pdf

SEOUL = ZoneInfo("Asia/Seoul")
T = {
    "title": Text(ko="지원 준비 보고서", en="Career report"), "created": Text(ko="작성일", en="Created"),
    "job": Text(ko="채용 공고", en="Job posting"), "gaps": Text(ko="부족하거나 약한 요건", en="Missing or weak requirements"),
    "show": Text(ko="경험이 있다면", en="If you have the experience"), "learn": Text(ko="경험이 없다면", en="If you do not"),
    "none": Text(ko="부족한 요건이 없습니다.", en="There are no gaps."), "improve": Text(ko="이력서 개선", en="Resume improvements"),
    "example": Text(ko="예시", en="Example"), "letter": Text(ko="자기소개서 피드백", en="Cover letter feedback (자기소개서)"),
    "good": Text(ko="좋은 점", en="What works"), "better": Text(ko="개선할 점", en="What to improve"), "rewrite": Text(ko="수정 제안", en="Suggested rewrite"),
}  # fmt: skip


def report_blocks(report: CareerReport, language: Language) -> list[Block]:
    tr = translator(language)
    blocks = [
        Block("title", tr(T["title"])), Block("notice", tr(report.disclaimer)),
        Block("small", f"{tr(T['created'])}: {report.created_at.astimezone(SEOUL):%Y-%m-%d %H:%M} (KST)"),
        Block("text", clean(f"{tr(T['job'])}: {' / '.join(x for x in (report.posting.title, report.posting.company) if x)}")),
        *match_blocks(report.match, language), Block("h1", tr(T["gaps"])),
    ]  # fmt: skip
    for g in report.advice.gaps:
        blocks += [Block("h2", clean(g.text)), Block("bullet", f"{tr(T['show'])}: {tr(g.show)}"), Block("bullet", f"{tr(T['learn'])}: {tr(g.learn)}")]
    if not report.advice.gaps:
        blocks.append(Block("text", tr(T["none"])))
    blocks.append(Block("h1", tr(T["improve"])))
    for i in report.advice.improvements:
        blocks += [Block("h2", tr(i.title)), Block("text", tr(i.detail))]
        if i.evidence:
            blocks.append(Block("small", evidence_text(i.evidence)))
        if i.example:
            blocks.append(Block("bullet", f"{tr(T['example'])}: {clean(i.example)}"))
    if report.letter:
        blocks.append(Block("h1", tr(T["letter"])))
    for x in report.letter:
        count = (f"공백 포함 {x.item.with_spaces}자, 공백 제외 {x.item.without_spaces}자" if language == "ko"
                 else f"{x.item.with_spaces} characters with spaces, {x.item.without_spaces} without")
        blocks += [Block("h2", clean(x.item.title) or "-"), Block("small", count)]
        if x.feedback:
            blocks += [Block("bullet", f"{tr(T['good'])}: {tr(x.feedback.good)}"), Block("bullet", f"{tr(T['better'])}: {tr(x.feedback.improve)}")]
            if x.feedback.rewrite:
                blocks.append(Block("bullet", f"{tr(T['rewrite'])}: {clean(x.feedback.rewrite)}"))
    if report.portfolio:
        blocks += portfolio_blocks(report.portfolio, language)
    return [*blocks, *question_blocks(report.questions, language)]  # the questions are always last


def export_report(report: CareerReport, language: Language, format_: str) -> bytes:
    write = write_docx if format_ == "docx" else write_pdf
    return write(report_blocks(report, language), translator(language)(report.disclaimer))
