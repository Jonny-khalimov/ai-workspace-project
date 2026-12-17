"""One applicant as PDF or DOCX: blinded like the page, with the interview questions at the end."""

from apps.hiring.schemas import ApplicantOut
from core.career.blocks import match_blocks, portfolio_blocks, question_blocks, translator
from core.career.schemas import Language, Text
from core.export.report import Block, clean, write_docx, write_pdf

T = {
    "applicant": Text(ko="지원자", en="Applicant"), "opening": Text(ko="채용 공고", en="Job opening"),
    "summary": Text(ko="요약", en="Summary"), "strengths": Text(ko="강점", en="Strengths"), "gaps": Text(ko="확인이 필요한 점", en="Gaps to check"),
}  # fmt: skip


def applicant_blocks(a: ApplicantOut, language: Language) -> list[Block]:
    tr = translator(language)
    blocks = [Block("title", f"{tr(T['applicant'])} {a.number}"), Block("notice", tr(a.banner)), Block("small", tr(a.ai_label)),
              Block("text", clean(f"{tr(T['opening'])}: {a.opening_title}"))]
    if a.summary:
        blocks += [Block("h1", tr(T["summary"])), Block("text", tr(a.summary.summary))]
        for title, items in (("strengths", a.summary.strengths), ("gaps", a.summary.gaps)):
            if items:
                blocks += [Block("h2", tr(T[title])), *(Block("bullet", tr(t)) for t in items)]
    blocks += match_blocks(a.match, language)
    if a.portfolio:
        blocks += portfolio_blocks(a.portfolio, language)
    return [*blocks, *(question_blocks(a.questions, language) if a.questions else [])]


def export_applicant(a: ApplicantOut, language: Language, format_: str) -> bytes:
    write = write_docx if format_ == "docx" else write_pdf
    return write(applicant_blocks(a, language), translator(language)(a.banner))
