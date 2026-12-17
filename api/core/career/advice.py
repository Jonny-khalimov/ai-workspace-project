"""Texts ABOUT the result: advice for the job seeker, a summary for HR.

The score is already decided (matching.py). The model only explains it, and it is not even told the
total, so it cannot repeat it wrongly. Every text is checked:
    - numbers, skills and awards must be in the resume or the posting (facts.invented),
    - references must be real lines,
    - a summary for HR may not mention a protected attribute.
A text that fails is dropped and a fixed text takes its place.
"""

import json
import logging
import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from core.career.facts import invented
from core.career.matching import cite
from core.career.privacy import mentions_protected
from core.career.reading import DATA_RULE, ask_json, numbered
from core.career.schemas import Evidence, Line, MatchResult, Posting, RequirementResult, Text
from core.career.skills import find_skills, mentions
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

type ImprovementKind = Literal["structure", "numbers", "keywords", "privacy", "clarity"]
MAX_IMPROVEMENTS = 8


class GapAdvice(BaseModel):
    """One required or preferred item that is missing or weak."""

    id: str
    text: str
    required: bool
    status: Literal["missing", "weak"]
    show: Text  # how to show it, if the person has the experience
    learn: Text  # how to learn or prove it, if not


class Improvement(BaseModel):
    kind: ImprovementKind
    title: Text
    detail: Text
    evidence: list[Evidence] = Field(default_factory=list)
    example: str | None = None  # a rewritten line, only with the person's own facts


class Advice(BaseModel):
    gaps: list[GapAdvice]
    improvements: list[Improvement]
    by_ai: bool


class ApplicantSummary(BaseModel):
    summary: Text
    strengths: list[Text]
    gaps: list[Text]
    by_ai: bool


def open_items(match: MatchResult) -> list[RequirementResult]:
    """Missing first, then weak; required before preferred."""
    items = [r for r in match.requirements if r.status in ("missing", "weak") and r.score is not None]
    return sorted(items, key=lambda r: (not r.required, r.score or 0))


# --- fixed texts (no AI) -----------------------------------------------------------------------------


def _standard_gap(r: RequirementResult) -> GapAdvice:
    names = ", ".join(r.missing or r.matched)
    weak = r.status == "weak" and not r.missing
    show = Text(
        ko=(f"{names}이(가) 기술 목록에만 있습니다. 실제로 사용한 업무나 프로젝트 문장에 이 이름을 직접 적으세요." if weak
            else f"{names} 경험이 있다면 어디에서 무엇을 했는지 경력이나 프로젝트에 한 줄로 적으세요. 예: [프로젝트 이름]에서 {names}을(를) 사용해 [한 일]을 했습니다."),
        en=(f"{names} is only in the list of skills. Name it in the sentence about the job or project where you used it." if weak
            else f"If you have used {names}, add one line to a job or project: where, and what you did. For example: \"Used {names} in [project name] to [what you did].\""),
    )  # fmt: skip
    learn = Text(
        ko=f"아직 경험이 없다면 {names}의 공식 문서 튜토리얼을 따라 하고, 작은 결과물을 만들어 README와 함께 공개하세요. 해 보지 않은 일을 이력서에 적지는 마세요.",
        en=f"If you have not used it yet, follow the official {names} tutorial, build something small and publish it with a README. Do not write experience that you do not have.",
    )
    return GapAdvice(id=r.id, text=r.text, required=r.required, status="weak" if r.status == "weak" else "missing", show=show, learn=learn)


def _standard_improvements(lines: Sequence[Line], posting: Posting, removed: Sequence[str]) -> list[Improvement]:
    """What code can see in every resume."""
    found: list[Improvement] = []
    if {"protected", "birth", "family", "address"} & set(removed):
        found.append(Improvement(
            kind="privacy", title=Text(ko="직무와 관계없는 개인정보를 빼세요", en="Remove personal details that do not matter for the job"),
            detail=Text(ko="이력서에 생년월일, 성별, 혼인 여부, 가족 같은 정보가 있습니다. 회사가 꼭 요구하지 않으면 적지 않아도 됩니다. AI에게 보내기 전에 모두 지웠습니다.",
                        en="Your resume has details such as birth date, sex, marital status or family. You do not need them unless the company insists. We removed all of them before the AI read the text.")))
    sections = {line.section for line in lines}
    for section, ko, en in (("career", "경력", "work experience"), ("projects", "프로젝트", "projects"), ("skills", "보유기술", "skills")):
        if section not in sections:
            found.append(Improvement(
                kind="structure", title=Text(ko=f"'{ko}' 항목을 만드세요", en=f"Add a section for {en}"),
                detail=Text(ko=f"'{ko}'이라는 제목을 찾지 못했습니다. 제목이 분명하면 사람도 프로그램도 빨리 찾습니다.",
                            en=f"We did not find a heading for {en}. A clear heading helps people and software to find it.")))
    without = [x for x in lines if x.section in ("career", "projects") and re.search(r"(?:습니다|함|했음|개발|운영|구축|[a-z])\.?$", x.text)
               and len(x.text) >= 12 and not re.search(r"\d", x.text) and not re.match(r"^[•\-*\s]*(?:역할|role)", x.text, re.I)]
    if without:
        found.append(Improvement(
            kind="numbers", title=Text(ko="결과를 숫자로 적으세요", en="Write results with numbers"),
            detail=Text(ko="아래 문장에는 숫자가 없습니다. 규모, 시간, 비율, 사용자 수 중에서 실제로 알고 있는 값을 넣으세요.",
                        en="These lines have no number. Add one that you really know: size, time, percentage or number of users."),
            evidence=[cite(line) for line in without[:4]], example=f"{without[0].text.lstrip('•- ').rstrip('.')} ([구체적 수치 입력])"))
    wanted = {s for r in posting.requirements for s in r.skills} | set(posting.tech_stack)
    listed_only = [s for s in sorted(wanted) if any(mentions(x.text, s) for x in lines if x.section == "skills")
                   and not any(mentions(x.text, s) for x in lines if x.section in ("career", "projects"))]
    if listed_only:
        names = ", ".join(listed_only[:6])
        found.append(Improvement(
            kind="keywords", title=Text(ko="공고의 핵심 단어를 경험 문장에 넣으세요", en="Use the keywords of the posting in your experience"),
            detail=Text(ko=f"{names}: 공고에 나오지만 이력서에서는 기술 목록에만 있습니다. 사용한 경험이 있다면 그 문장에 적으세요.",
                        en=f"{names}: the posting asks for this, but your resume has it only in the list of skills. If you used it, say where.")))
    return found


# --- job seeker ------------------------------------------------------------------------------------

ADVICE_PROMPT = f"""You advise a job seeker about ONE application. Fixed rules have already decided what is missing. Reply in JSON. {DATA_RULE}
- gaps: one entry per id under NOT MET.
  show_ko, show_en: how to show this in the resume IF the person already has the experience. Point at a job or project of the
  RESUME where it would fit.
  learn_ko, learn_en: a concrete way to learn or prove it in a few weeks (what to build, what to publish).
- improvements: 3 to 5 changes to the RESUME, most useful first. kind: "structure", "numbers", "keywords" or "clarity".
  title_ko, title_en: short. detail_ko, detail_en: 1 or 2 sentences, concrete for this posting.
  refs: the lines it is about, e.g. ["L7"].
  example: one improved line in the language of the resume, built ONLY from facts in that line. Where a number is missing write
  [구체적 수치 입력] (English resume: [add a number]). "" if it makes no sense.
- Never invent experience, numbers, companies, awards or skills. Never advise to lie. Never mention a score.
- Simple, polite Korean (합니다체) and simple English."""


class XGap(BaseModel):
    id: str
    show_ko: str = Field(max_length=600)
    show_en: str = Field(max_length=800)
    learn_ko: str = Field(max_length=600)
    learn_en: str = Field(max_length=800)


class XImprovement(BaseModel):
    kind: str = "clarity"
    title_ko: str = Field(max_length=120)
    title_en: str = Field(max_length=160)
    detail_ko: str = Field(max_length=600)
    detail_en: str = Field(max_length=800)
    refs: list[str] = Field(default_factory=list)
    example: str = Field(default="", max_length=500)


class CareerAdvice(BaseModel):
    gaps: list[XGap] = Field(default_factory=list)
    improvements: list[XImprovement] = Field(default_factory=list)


def posting_text(posting: Posting) -> str:
    """The company name is left out: it adds nothing, and the model should not flatter."""
    return json.dumps(posting.model_dump(exclude={"company"}, exclude_defaults=True), ensure_ascii=False)


def _fine(texts: Sequence[str], sources: Sequence[str]) -> bool:
    return all(t.strip() for t in texts) and not any(invented(t, sources, names=False) for t in texts)


async def advise(gateway: LLMGateway, posting: Posting, match: MatchResult, lines: Sequence[Line], removed: Sequence[str]) -> Advice:
    items = open_items(match)
    gaps = {r.id: _standard_gap(r) for r in items}
    standard = _standard_improvements(lines, posting, removed)
    not_met = [{"id": r.id, "text": r.text, "required": r.required, "status": r.status, "missing": r.missing or r.matched} for r in items]
    wanted = posting_text(posting)
    try:
        found = await ask_json(
            gateway, ADVICE_PROMPT,
            f"POSTING:\n{wanted}\n\nNOT MET:\n{json.dumps(not_met, ensure_ascii=False)}\n\nRESUME:\n{numbered(lines)}", CareerAdvice)
    except LLMError as exc:
        logger.warning("career_advice_unavailable error=%s", type(exc).__name__)
        return Advice(gaps=list(gaps.values()), improvements=standard, by_ai=False)

    by_ref = {line.ref: line for line in lines}
    known = [line.text for line in lines] + [wanted]
    for gap in found.gaps:
        # "How to learn it" may name other tools and durations; "how to show it" is about this resume.
        if gap.id in gaps and _fine([gap.show_ko, gap.show_en], known) and gap.learn_ko.strip() and gap.learn_en.strip():
            gaps[gap.id].show = Text(ko=gap.show_ko.strip(), en=gap.show_en.strip())
            gaps[gap.id].learn = Text(ko=gap.learn_ko.strip(), en=gap.learn_en.strip())
    improvements = [i for i in standard if i.kind in ("privacy", "structure")]
    for x in found.improvements[:6]:
        cited = [by_ref[r] for r in dict.fromkeys(x.refs) if r in by_ref][:4]
        if not _fine([x.title_ko, x.title_en, x.detail_ko, x.detail_en], known):
            continue
        # An example line may use only the facts of the lines it improves.
        example = x.example.strip() if cited and x.example.strip() and not invented(x.example, [c.text for c in cited]) else None
        kind: ImprovementKind = x.kind if x.kind in ("structure", "numbers", "keywords") else "clarity"  # type: ignore[assignment]
        improvements.append(Improvement(kind=kind, title=Text(ko=x.title_ko, en=x.title_en), detail=Text(ko=x.detail_ko, en=x.detail_en),
                                        evidence=[cite(c) for c in cited], example=example))
    have = {i.kind for i in improvements}
    improvements += [i for i in standard if i.kind not in have]
    logger.info("career_advice gaps=%d improvements=%d of=%d", len(found.gaps), len(improvements), len(found.improvements))
    return Advice(gaps=list(gaps.values()), improvements=improvements[:MAX_IMPROVEMENTS], by_ai=True)


# --- HR ----------------------------------------------------------------------------------------------

SUMMARY_PROMPT = f"""You summarize ONE applicant for a person in HR, from a resume without personal data. Reply in JSON. {DATA_RULE}
- summary_ko, summary_en: 2 or 3 neutral sentences: kind of work, main experience, how it relates to the POSTING.
- strengths and gaps: up to 3 each, one sentence, only about the job. Each with refs (lines, e.g. ["L4"]); for gaps refs may be empty.
- Use ONLY the RESUME and the RULE RESULTS. Never invent anything. Never give a score, a rank or advice to hire or reject.
- Write "지원자" in Korean and "the applicant" or "they" in English. Never guess or mention sex, age, family, marriage, hometown,
  nationality, religion, health, military service or a school."""


class XPoint(BaseModel):
    ko: str = Field(max_length=400)
    en: str = Field(max_length=500)
    refs: list[str] = Field(default_factory=list)


class HiringSummary(BaseModel):
    summary_ko: str = Field(max_length=900)
    summary_en: str = Field(max_length=1200)
    strengths: list[XPoint] = Field(default_factory=list)
    gaps: list[XPoint] = Field(default_factory=list)


_VERDICT = re.compile(r"채용(?:을|하)|합격|불합격|탈락|추천(?:합|드)|\b(?:hire|reject|shortlist|recommend)\w*", re.I)


def standard_summary(match: MatchResult, lines: Sequence[Line]) -> ApplicantSummary:
    """Built from the rule results alone."""
    met = [r for r in match.requirements if r.status == "met"]
    missing = [r for r in match.requirements if r.status == "missing"]
    skills = sorted(find_skills("\n".join(x.text for x in lines if x.section in ("career", "projects"))))[:6]
    names = ", ".join(skills)
    return ApplicantSummary(
        summary=Text(ko=f"경력 {match.years:g}년. 경력과 프로젝트에서 확인한 기술: {names or '없음'}. 요건 {len(met)}개를 충족했고 {len(missing)}개는 확인하지 못했습니다.",
                     en=f"{match.years:g} years of experience. Skills found in jobs and projects: {names or 'none'}. {len(met)} items met, {len(missing)} not found."),
        strengths=[Text(ko=f"{r.text}: 확인됨", en=f"{r.text}: found") for r in met[:3]],
        gaps=[Text(ko=f"{r.text}: 이력서에서 찾지 못함", en=f"{r.text}: not found in the resume") for r in missing[:3]], by_ai=False)


async def summarize(gateway: LLMGateway, posting: Posting, match: MatchResult, lines: Sequence[Line]) -> ApplicantSummary:
    fallback = standard_summary(match, lines)
    wanted = posting_text(posting)
    results = json.dumps([{"text": r.text, "status": r.status, "missing": r.missing} for r in match.requirements], ensure_ascii=False)
    try:
        found = await ask_json(gateway, SUMMARY_PROMPT, f"POSTING:\n{wanted}\n\nRULE RESULTS:\n{results}\n\nRESUME:\n{numbered(lines)}", HiringSummary)
    except LLMError as exc:
        logger.warning("career_summary_unavailable error=%s", type(exc).__name__)
        return fallback
    resume = [line.text for line in lines]
    known = [*resume, wanted, f"{match.years:g}"]
    refs = {line.ref for line in lines}

    def fine(*texts: str, sources: Sequence[str] = known) -> bool:
        return _fine(texts, sources) and not any(mentions_protected(t) or _VERDICT.search(t) for t in texts)

    # A strength is something the applicant HAS, so the posting is not a source for it.
    strengths = [Text(ko=p.ko, en=p.en) for p in found.strengths[:3]
                 if set(p.refs) & refs and fine(p.ko, p.en, sources=[*resume, f"{match.years:g}"])]
    gaps = [Text(ko=p.ko, en=p.en) for p in found.gaps[:3] if fine(p.ko, p.en)]
    good = fine(found.summary_ko, found.summary_en)
    return ApplicantSummary(summary=Text(ko=found.summary_ko, en=found.summary_en) if good else fallback.summary,
                            strengths=strengths or fallback.strengths, gaps=gaps or fallback.gaps, by_ai=good)
