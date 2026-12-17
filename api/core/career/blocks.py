"""Parts of a report as document blocks. Shared by the job seeker's report and HR's applicant report."""

from collections.abc import Callable, Sequence

from core.career.portfolio.schemas import CRITERION_LABELS, Point, PortfolioReview
from core.career.schemas import Evidence, Language, MatchResult, Question, QuestionGroup, Text
from core.export.report import Block, clean

STATUS = {
    "met": Text(ko="충족", en="Met"), "weak": Text(ko="약함", en="Weak"), "missing": Text(ko="없음", en="Missing"),
    "unscored": Text(ko="직접 확인", en="Check yourself"),
}  # fmt: skip
GROUPS: dict[QuestionGroup, Text] = {
    "technical": Text(ko="직무/기술", en="Technical"), "project": Text(ko="프로젝트 심층", en="Projects in depth"),
    "behavioral": Text(ko="인성/행동 (STAR)", en="Behavioral (STAR)"), "company": Text(ko="회사·직무 이해", en="Company and job"),
    "gap": Text(ko="부족한 요건", en="Gaps"),
}  # fmt: skip
T = {
    "score": Text(ko="적합도 점수", en="Match score"), "requirements": Text(ko="요건별 결과", en="Result per requirement"),
    "evidence": Text(ko="근거", en="Evidence"), "portfolio": Text(ko="포트폴리오 검토", en="Portfolio review"),
    "strengths": Text(ko="강점", en="Strengths"), "improvements": Text(ko="개선할 점", en="Improvements"),
    "first": Text(ko="먼저 할 일", en="Do these first"), "coverage": Text(ko="읽은 범위", en="What was read"),
    "questions": Text(ko="면접 질문", en="Interview questions"), "why": Text(ko="질문 이유", en="Why it is asked"),
    "good": Text(ko="좋은 답변", en="A good answer"), "outline": Text(ko="답변 구성", en="Your answer outline"),
}  # fmt: skip
type Translate = Callable[[Text], str]


def translator(language: Language) -> Translate:
    return lambda text: clean(text.en if language == "en" else text.ko)


def evidence_text(evidence: Sequence[Evidence]) -> str:
    return clean("; ".join(f"{e.ref} \"{e.quote}\"" if e.quote else e.ref for e in evidence))


def match_blocks(match: MatchResult, language: Language) -> list[Block]:
    tr = translator(language)
    blocks = [Block("h1", f"{tr(T['score'])}: {match.total:g} / 100")]
    for c in match.components:
        blocks.append(Block("bullet", f"{tr(c.label)}: {c.score:g} / 100 x {c.weight:.0%} = {c.points:g}. {tr(c.detail)}"))
    blocks.append(Block("h2", tr(T["requirements"])))
    for r in match.requirements:
        blocks.append(Block("bullet", f"[{tr(STATUS[r.status])}] {clean(r.text)}: {tr(r.note)}"))
        if r.evidence:
            blocks.append(Block("small", f"{tr(T['evidence'])}: {evidence_text(r.evidence[:3])}"))
    return blocks


def portfolio_blocks(review: PortfolioReview, language: Language) -> list[Block]:
    tr = translator(language)

    def points(title: Text, items: Sequence[Point], *, numbered: bool = False) -> list[Block]:
        if not items:
            return []
        lines = [Block("bullet", f"{f'{n}. ' if numbered else ''}{tr(p.text)}" + (f" ({', '.join(e.ref for e in p.evidence)})" if p.evidence else ""))
                 for n, p in enumerate(items, start=1)]
        return [Block("h2", tr(title)), *lines]

    blocks = [Block("h1", tr(T["portfolio"])), Block("text", tr(review.summary))]
    blocks += points(T["strengths"], review.strengths) + points(T["improvements"], review.improvements)
    blocks += points(T["first"], review.recommendations, numbered=True)
    for p in review.projects:
        blocks.append(Block("h2", clean(p.title)))
        blocks += [Block("bullet", f"{tr(CRITERION_LABELS[s.criterion])}: {s.score}/5. {tr(s.comment)}") for s in p.scores]
        blocks.append(Block("small", clean(" / ".join(tr(s.note) for s in p.signals))))
    blocks.append(Block("h2", tr(T["coverage"])))
    blocks += [Block("bullet", clean(f"{c.label}: {tr(c.reason)}")) for c in review.coverage]
    blocks.append(Block("small", tr(review.limit_note)))
    return blocks


def question_blocks(questions: Sequence[Question], language: Language) -> list[Block]:
    tr = translator(language)
    blocks = [Block("h1", tr(T["questions"]))]
    group = None
    for n, q in enumerate(questions, start=1):
        if q.group != group:
            group = q.group
            blocks.append(Block("h2", tr(GROUPS[group])))
        blocks.append(Block("text", f"Q{n}. {tr(q.question)}"))
        blocks.append(Block("bullet", f"{tr(T['why'])}: {tr(q.why)}"))
        blocks.append(Block("bullet", f"{tr(T['good'])}: {tr(q.good_answer)}"))
        if q.outline:
            blocks.append(Block("bullet", f"{tr(T['outline'])}: {tr(q.outline)}"))
    return blocks
