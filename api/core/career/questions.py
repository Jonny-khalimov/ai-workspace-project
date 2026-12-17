"""Interview questions, for both doors. 10-15, in five groups:

    technical 직무/기술   project 프로젝트 심층   behavioral 인성/행동 (STAR)   company 회사·직무   gap 부족한 요건

The model writes them, code checks each one: a project question must point at a real line of the
resume or portfolio, an answer outline may use only the person's own facts, and no question may touch a
protected attribute (age, marriage, family ...). What is missing afterwards is filled from a fixed
list, so there are always at least 10, also when the AI is not available.
"""

import json
import logging
from collections.abc import Sequence

from pydantic import BaseModel, Field

from core.career.facts import invented
from core.career.matching import cite
from core.career.privacy import mentions_protected
from core.career.reading import DATA_RULE, ask_json, numbered
from core.career.schemas import QUESTION_GROUPS, Evidence, Line, MatchResult, Posting, Question, QuestionGroup, Text
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

MINIMUM, MAXIMUM = 10, 15
PER_GROUP = 4
MIN_PORTFOLIO = 2  # questions about the reviewed portfolio, when there is one

PROMPT = f"""You prepare a job interview. Reply in JSON. {DATA_RULE}
Write 13 questions: 3 "technical", 4 "project", 3 "behavioral", 1 "company", 2 "gap".
- technical: about the skills the POSTING asks for. project: about ONE concrete project or job in the RESUME or PORTFOLIO.
- behavioral: answered with STAR (situation, task, action, result). company: understanding of the job.
- gap: about a requirement listed under NOT MET, asked fairly ("How would you ...?").
- refs: where the question comes from, e.g. ["L12"] or ["repo1:README.md"]. "project" questions need at least one.{{portfolio}}
- question, why (why it is asked) and good (what a good answer shows): each in Korean (_ko) and English (_en), 1 or 2 sentences.
- outline_ko, outline_en: {{outline}}
- Never ask about, or mention, age, sex, marriage, children, family, hometown, religion, health, military service or
  the name of a school. Never invent a project, number or technology."""
OUTLINE = """a short answer plan for the candidate (3 steps), built ONLY from facts in the RESUME or PORTFOLIO. Where a fact is
  missing write a placeholder such as [구체적 수치 입력] (in English: [add a number])."""
NO_OUTLINE = 'always "".'
PORTFOLIO_RULE = "\n  At least 3 of the project questions must be about the PORTFOLIO and cite its refs."


class XQuestion(BaseModel):
    group: str
    question_ko: str = Field(max_length=500)
    question_en: str = Field(max_length=700)
    why_ko: str = Field(max_length=500)
    why_en: str = Field(max_length=700)
    good_ko: str = Field(max_length=600)
    good_en: str = Field(max_length=800)
    outline_ko: str = Field(max_length=1200)  # required, "" for HR: a real model leaves optional fields out
    outline_en: str = Field(max_length=1500)
    refs: list[str] = Field(default_factory=list)


class InterviewQuestions(BaseModel):
    questions: list[XQuestion]


def _q(group: QuestionGroup, ko: str, en: str, why_ko: str, why_en: str, good_ko: str, good_en: str,
       evidence: list[Evidence] | None = None) -> Question:
    return Question(group=group, question=Text(ko=ko, en=en), why=Text(ko=why_ko, en=why_en),
                    good_answer=Text(ko=good_ko, en=good_en), evidence=evidence or [])


_STAR_KO, _STAR_EN = "상황, 맡은 일, 직접 한 행동, 결과를 순서대로 말합니다.", "Situation, task, your own action and the result, in this order."


def standard_questions(posting: Posting, match: MatchResult, lines: Sequence[Line], portfolio: dict[str, str]) -> list[Question]:
    """Fixed wording, filled with the person's own lines. Used when the model gives too few."""
    found: list[Question] = []
    for r in [r for r in match.requirements if r.status in ("missing", "weak") and r.score is not None][:3]:
        names = ", ".join(r.missing or r.matched)
        found.append(_q("gap", f"이력서에서 {names} 경험이 뚜렷하게 보이지 않습니다. 필요해지면 어떻게 익히고 적용하시겠습니까?",
                        f"Your resume does not clearly show {names}. How would you learn it and use it on the job?",
                        "공고의 요건 중 확인되지 않은 부분입니다.", "This requirement of the posting was not confirmed.",
                        "비슷한 기술을 익힌 경험과 구체적인 학습 계획을 말합니다.", "A similar thing they learned before, and a concrete plan.", r.evidence[:1]))
    for r in [r for r in match.requirements if r.status == "met" and r.matched][:3]:
        names = ", ".join(r.matched)
        found.append(_q("technical", f"{names}을(를) 실제 업무에서 어떻게 사용했고, 왜 그 방법을 선택했습니까?", f"How did you use {names} in real work, and why did you choose that approach?",
                        "공고가 요구하는 기술을 깊이 있게 아는지 봅니다.", "It shows how deep the required knowledge is.",
                        "선택한 이유, 대안, 어려웠던 점을 함께 설명합니다.", "The reason, the alternatives and what was difficult.", r.evidence[:1]))
    for title, ref in list({title: ref for ref, title in reversed(portfolio.items())}.items())[::-1][:3]:  # one per project
        found.append(_q("project", f"포트폴리오의 '{title}'에서 가장 어려웠던 기술적 결정은 무엇이었고, 지금 다시 만든다면 무엇을 바꾸시겠습니까?",
                        f"What was the hardest technical decision in '{title}' from your portfolio, and what would you change today?",
                        "직접 만든 결과물을 얼마나 이해하는지 봅니다.", "It shows how well they know their own work.",
                        "문제, 선택지, 결정 이유, 배운 점을 말합니다.", "The problem, the options, the reason and the lesson.", [Evidence(ref=ref, quote=title)]))
    for line in [x for x in lines if x.section in ("projects", "career") and len(x.text) >= 12][:3]:
        found.append(_q("project", f"이력서에 적은 \"{line.text[:60]}\"에서 본인이 직접 맡은 부분은 무엇입니까?", f'In "{line.text[:60]}" from your resume, which part did you do yourself?',
                        "팀 성과와 개인의 기여를 구분하려는 질문입니다.", "It separates the team's result from the person's own part.",
                        "자신의 역할과 결과를 구체적으로 설명합니다.", "Their own role and result, in concrete terms.", [cite(line)]))
    found += [
        _q("behavioral", "동료와 의견이 달랐던 경험과 해결한 방법을 말씀해 주세요.", "Tell me about a disagreement with a colleague and how you solved it.",
           "함께 일하는 방식을 봅니다.", "It shows how they work with others.", _STAR_KO, _STAR_EN),
        _q("behavioral", "실수하거나 실패한 경험과 그 후에 바꾼 점을 말씀해 주세요.", "Tell me about a mistake or failure and what you changed afterwards.",
           "배우는 태도를 봅니다.", "It shows how they learn.", _STAR_KO, _STAR_EN),
        _q("behavioral", "마감이 촉박했을 때 우선순위를 어떻게 정했습니까?", "How did you set priorities when a deadline was tight?",
           "압박 속에서 판단하는 방식을 봅니다.", "It shows judgement under pressure.", _STAR_KO, _STAR_EN),
        _q("company", "이 직무에서 가장 중요한 일이 무엇이라고 생각합니까?", "What do you think matters most in this job?",
           "담당 업무를 이해하고 지원했는지 봅니다.", "It shows whether they understand the job.", "공고의 담당 업무와 자신의 경험을 연결합니다.", "They connect the duties in the posting with their experience."),
        _q("company", "입사 후 첫 3개월 동안 무엇을 하시겠습니까?", "What would you do in your first three months?",
           "현실적인 기대를 가지고 있는지 봅니다.", "It shows whether expectations are realistic.", "배우기, 작은 기여, 피드백 순서로 계획을 말합니다.", "A plan: learn, contribute something small, get feedback."),
        _q("technical", "최근에 새로 배운 기술과 배운 방법을 설명해 주세요.", "Describe a technology you learned recently and how you learned it.",
           "스스로 배우는 습관을 봅니다.", "It shows whether they keep learning.", "배운 이유와 직접 만들어 본 것을 말합니다.", "Why they learned it and what they built with it."),
        _q("technical", "서비스에 문제가 생겼을 때 원인을 찾는 순서를 설명해 주세요.", "Explain the steps you take to find the cause of a problem in a running service.",
           "문제를 체계적으로 푸는지 봅니다.", "It shows whether they solve problems step by step.", "관찰, 가설, 확인, 재발 방지를 말합니다.", "Observe, form a hypothesis, check it, prevent it next time."),
        _q("behavioral", "맡은 일을 스스로 개선한 경험을 말씀해 주세요.", "Tell me about something you improved without being asked.",
           "주도성을 봅니다.", "It shows initiative.", _STAR_KO, _STAR_EN),
    ]  # fmt: skip
    return found


def check_questions(found: Sequence[XQuestion], sources: dict[str, Evidence], facts: Sequence[str], known: Sequence[str],
                    *, outlines: bool) -> list[Question]:
    """`facts`: what the person said (for outlines). `known`: facts + posting (for the question itself)."""
    accepted: list[Question] = []
    for x in found:
        evidence = [sources[r] for r in dict.fromkeys(x.refs) if r in sources][:3]
        written = [x.question_ko, x.question_en, x.why_ko, x.why_en, x.good_ko, x.good_en]
        if x.group not in QUESTION_GROUPS or not all(t.strip() for t in written):
            continue
        if x.group == "project" and not evidence:
            continue  # about a project nobody has seen
        if any(mentions_protected(t) for t in (*written, x.outline_ko, x.outline_en)):
            continue
        if invented(f"{x.question_ko}\n{x.question_en}", known, names=False):
            continue
        outline = None
        if outlines and x.outline_ko.strip() and x.outline_en.strip():
            if not invented(x.outline_ko, facts, names=False) and not invented(x.outline_en, facts, names=False):
                outline = Text(ko=x.outline_ko.strip(), en=x.outline_en.strip())
        accepted.append(Question(
            group=x.group, question=Text(ko=x.question_ko, en=x.question_en), why=Text(ko=x.why_ko, en=x.why_en),  # type: ignore[arg-type]
            good_answer=Text(ko=x.good_ko, en=x.good_en), outline=outline, evidence=evidence))
    return accepted


def _is_portfolio(question: Question) -> bool:
    return any(not e.ref.startswith("L") for e in question.evidence)


def complete(accepted: list[Question], standard: list[Question], *, portfolio: bool) -> list[Question]:
    """10-15 questions, every group present, sorted by group."""
    chosen: list[Question] = []
    for group in QUESTION_GROUPS:
        chosen += [q for q in accepted if q.group == group][:PER_GROUP]
    chosen = chosen[:MAXIMUM]
    spare = [q for q in standard if q.question.ko not in {c.question.ko for c in chosen}]

    def add(wanted: list[Question]) -> None:
        for q in wanted:
            if len(chosen) >= MAXIMUM:  # make room in the biggest group
                biggest = max(QUESTION_GROUPS, key=lambda g: sum(c.group == g for c in chosen))
                chosen.remove(next(c for c in reversed(chosen) if c.group == biggest and not _is_portfolio(c)))
            chosen.append(q)
            spare.remove(q)

    for group in QUESTION_GROUPS:
        if not any(c.group == group for c in chosen):
            add([q for q in spare if q.group == group][:1])
    if portfolio:
        add([q for q in spare if _is_portfolio(q)][: max(0, MIN_PORTFOLIO - sum(map(_is_portfolio, chosen)))])
    add(spare[: max(0, MINIMUM - len(chosen))])
    return sorted(chosen, key=lambda q: QUESTION_GROUPS.index(q.group))


async def interview_questions(
    gateway: LLMGateway, posting: Posting, match: MatchResult, lines: Sequence[Line], *,
    outlines: bool, portfolio: dict[str, tuple[str, str]] | None = None,
) -> list[Question]:
    """`portfolio`: ref -> (title, what was read there). `outlines`: only for the job seeker."""
    portfolio = portfolio or {}
    posting_text = json.dumps(posting.model_dump(exclude={"company"}, exclude_defaults=True), ensure_ascii=False)
    gaps = [{"text": r.text, "missing": r.missing} for r in match.requirements if r.status in ("missing", "weak") and r.score is not None]
    parts = [f"POSTING:\n{posting_text}", f"NOT MET:\n{json.dumps(gaps, ensure_ascii=False)}", f"RESUME:\n{numbered(lines)}"]
    if portfolio:
        parts.append("PORTFOLIO:\n" + "\n".join(f"{ref} ({title}): {text[:500]}" for ref, (title, text) in portfolio.items()))
    system = PROMPT.format(outline=OUTLINE if outlines else NO_OUTLINE, portfolio=PORTFOLIO_RULE if portfolio else "")
    standard = standard_questions(posting, match, lines, {ref: title for ref, (title, _) in portfolio.items()})
    try:
        found = await ask_json(gateway, system, "\n\n".join(parts), InterviewQuestions, max_tokens=12_000)
    except LLMError as exc:
        logger.warning("career_questions_unavailable error=%s", type(exc).__name__)
        return complete([], standard, portfolio=bool(portfolio))
    sources = {line.ref: cite(line) for line in lines} | {ref: Evidence(ref=ref, quote=title) for ref, (title, _) in portfolio.items()}
    facts = [line.text for line in lines] + [f"{title}\n{text}" for title, text in portfolio.values()]
    accepted = check_questions(found.questions, sources, facts, [*facts, posting_text], outlines=outlines)
    logger.info("career_questions accepted=%d of=%d", len(accepted), len(found.questions))
    return complete(accepted, standard, portfolio=bool(portfolio))
