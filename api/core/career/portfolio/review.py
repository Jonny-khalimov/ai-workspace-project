"""The rubric review: the same six questions for every project, with evidence, or no score.

    signals (code) -> rule scores + upper limits -> the AI reads the text and scores 1-5
                   -> guard: evidence must exist, numbers and technologies must occur in THAT project

A score without valid evidence is replaced by the rule score. The AI never sees an owner's name,
stars or followers (sources.py removes them), so they cannot change anything.
"""

import logging
from collections.abc import Sequence

from pydantic import BaseModel, Field

from core.career.advice import posting_text
from core.career.facts import invented
from core.career.portfolio.schemas import (
    CRITERIA,
    CRITERION_LABELS,
    Coverage,
    Criterion,
    Material,
    Point,
    PortfolioReview,
    ProjectReview,
    RubricScore,
)
from core.career.portfolio.signals import caps, rule_scores
from core.career.privacy import mentions_protected
from core.career.reading import DATA_RULE, ask_json
from core.career.schemas import Evidence, Posting, Text
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

RUBRIC_PROMPT = f"""You review portfolio projects with one fixed rubric, the same for everybody. Reply in JSON. {DATA_RULE}
Score every project on all six criteria, 1 (weak) to 5 (excellent). 3 = normal for a working professional.
- impact: is the problem and the result clear? Are there numbers?      - depth: technical (or design) depth and quality
- relevance: how well it fits the JOB (no job given: 3)                - documentation: how well it is explained
- completeness: working demo, tests, CI, finished look                 - ownership: is it clear what this person did?
Each score needs "refs": the sources you saw it in, copied exactly, e.g. ["repo1:README.md"]. No source = do not give the score.
comment_ko, comment_en: one sentence that says what you saw there.
Then overall: summary_ko, summary_en (2 or 3 balanced sentences), strengths (up to 3), improvements (up to 3) and
recommendations (5, most useful first, each small and doable, e.g. "add a 3-line setup section to the README of repo1"), each with refs.
- Say only what the SOURCES show. Never invent features, users, numbers or technologies. The code was not executed.
- Judge the work only. Never mention or guess who made it, a school, age or sex. [OWNER] is the person whose work this is.
- Simple, polite Korean (합니다체) and simple English."""


class XScore(BaseModel):
    criterion: str
    score: int
    comment_ko: str = Field(max_length=500)
    comment_en: str = Field(max_length=700)
    refs: list[str] = Field(default_factory=list)


class XProjectScores(BaseModel):
    id: str
    scores: list[XScore] = Field(default_factory=list)


class XPoint(BaseModel):
    ko: str = Field(max_length=500)
    en: str = Field(max_length=700)
    refs: list[str] = Field(default_factory=list)


class PortfolioRubric(BaseModel):
    projects: list[XProjectScores] = Field(default_factory=list)
    summary_ko: str = Field(default="", max_length=1000)
    summary_en: str = Field(default="", max_length=1400)
    strengths: list[XPoint] = Field(default_factory=list)
    improvements: list[XPoint] = Field(default_factory=list)
    recommendations: list[XPoint] = Field(default_factory=list)


def wanted_skills(posting: Posting | None) -> frozenset[str]:
    return frozenset() if posting is None else frozenset([s for r in posting.requirements for s in r.skills] + posting.tech_stack)


def allowed_refs(m: Material) -> dict[str, Evidence]:
    """Everything that may be cited for a project: texts that were read and paths found by the signals."""
    refs = {ref: Evidence(ref=ref, quote=ref.split(":", 1)[1]) for ref in m.texts}
    for s in m.signals:
        for e in s.evidence:
            refs.setdefault(e.ref, e)
    if m.kind == "pdf":
        refs = {ref: e.model_copy(update={"page": int(ref.rsplit("p", 1)[1])}) for ref, e in refs.items()}
    return refs


def _sources(m: Material) -> list[str]:
    signals = [f"{s.note.ko}\n{s.note.en}" for s in m.signals]
    return [m.title, " ".join(m.languages), *m.texts, *m.texts.values(), *signals]


def _block(m: Material) -> str:
    signals = "\n".join(f"- {s.id}: {s.status} ({s.note.en})" for s in m.signals)
    texts = "\n\n".join(f'<source id="{ref}">\n{text}\n</source>' for ref, text in m.texts.items())
    return f'<project id="{m.id}" kind="{m.kind}" title="{m.title}" languages="{", ".join(m.languages)}">\nSIGNALS:\n{signals}\n\n{texts}\n</project>'


# --- fixed texts ----------------------------------------------------------------------------------------

_LEVEL = {1: ("매우 부족합니다", "very weak"), 2: ("부족합니다", "weak"), 3: ("보통입니다", "average"), 4: ("좋습니다", "good"), 5: ("매우 좋습니다", "very good")}
_FIXES: tuple[tuple[str, str, str], ...] = (  # signal, Korean, English; most useful first
    ("readme", "{t}에 README를 만들어 무엇을 해결하는 프로젝트인지 세 문장으로 적으세요.", "Write a README for {t}: three sentences about the problem it solves."),
    ("setup", "{t}의 README에 설치와 실행 방법을 세 줄로 추가하세요.", "Add a 3-line setup section to the README of {t}."),
    ("demo", "{t}에 열리는 데모 링크나 짧은 시연 영상을 추가하세요.", "Add a working demo link or a short video to {t}."),
    ("tests", "{t}의 핵심 기능에 테스트를 몇 개 추가하세요.", "Add a few tests for the main feature of {t}."),
    ("screenshots", "{t}의 README에 화면 이미지를 한 장 넣으세요.", "Put one screenshot in the README of {t}."),
    ("ci", "{t}에 테스트를 자동으로 실행하는 GitHub Actions 설정을 추가하세요.", "Add a GitHub Actions file to {t} that runs the tests."),
    ("links", "{t}에서 열리지 않는 링크를 고치세요.", "Fix the broken links in {t}."),
    ("tech_stack", "{t}의 README에 사용한 기술과 선택한 이유를 적으세요.", "Name the technologies in the README of {t}, and why you chose them."),
    ("license", "{t}에 라이선스 파일을 추가하세요.", "Add a license file to {t}."),
)


def _standard_recommendations(materials: Sequence[Material]) -> list[Point]:
    found = []
    for signal, ko, en in _FIXES:
        for m in materials:
            if m.kind == "repo" and m.signal(signal) in ("missing", "partial"):  # type: ignore[arg-type]
                found.append(Point(text=Text(ko=ko.format(t=m.title), en=en.format(t=m.title)),
                                   evidence=next((s.evidence[:1] for s in m.signals if s.id == signal), [])))
    for m in materials:
        if m.kind != "repo":
            found.append(Point(text=Text(ko=f"{m.title}의 대표 작업에 맡은 역할과 결과를 숫자로 적으세요.", en=f"For the main work in {m.title}, write your role and the result with a number."),
                               evidence=list(allowed_refs(m).values())[:1]))
    return found


def _standard_points(materials: Sequence[Material], status: str) -> list[Point]:
    return [Point(text=Text(ko=f"{m.title}: {s.note.ko}", en=f"{m.title}: {s.note.en}"), evidence=s.evidence[:2])
            for m in materials for s in m.signals if s.status == status and s.id not in ("text", "pages")][:3]


def _rule_score(m: Material, criterion: Criterion, score: int) -> RubricScore:
    label = CRITERION_LABELS[criterion]
    relevant = {"impact": ("readme",), "depth": ("tests", "ci"), "relevance": ("tech_stack",), "documentation": ("readme", "setup", "screenshots", "docs"),
                "completeness": ("tests", "ci", "demo"), "ownership": ("activity",)}[criterion]
    evidence = [e for s in m.signals if s.id in (*relevant, "text", "pages") for e in s.evidence[:1]][:3]
    return RubricScore(criterion=criterion, score=score, by_ai=False, evidence=evidence, comment=Text(
        ko=f"{label.ko}: 확인한 항목 기준으로 {_LEVEL[score][0]}.", en=f"{label.en}: {_LEVEL[score][1]}, judging by the signals we checked."))


# --- review ------------------------------------------------------------------------------------------------


def _merge(materials: Sequence[Material], found: Sequence[PortfolioRubric], coverage: list[Coverage], wanted: frozenset[str],
           posting: str) -> PortfolioReview:
    refs = {m.id: allowed_refs(m) for m in materials}
    every_ref = {ref: e for r in refs.values() for ref, e in r.items()}
    everything = [posting, *(s for m in materials for s in _sources(m))]
    rules = {m.id: rule_scores(m, wanted) for m in materials}
    given = {p.id: p for x in found for p in x.projects}
    projects, accepted = [], 0
    for m in materials:
        own, limits, scores = _sources(m), caps(m), []
        answers = {s.criterion: s for s in (given[m.id].scores if m.id in given else [])}
        for criterion in CRITERIA:
            x = answers.get(criterion)
            evidence = [refs[m.id][r] for r in dict.fromkeys(x.refs) if r in refs[m.id]][:3] if x else []
            # "relevance" is about the job, so the posting is a source for it. For the rest only the project itself is.
            sources = [*own, posting] if criterion == "relevance" else own
            if x and evidence and 1 <= x.score <= 5 and _true(sources, x.comment_ko, x.comment_en):
                scores.append(RubricScore(criterion=criterion, score=min(x.score, limits[criterion]), by_ai=True, evidence=evidence,
                                          comment=Text(ko=x.comment_ko, en=x.comment_en)))
                accepted += 1
            else:
                scores.append(_rule_score(m, criterion, min(rules[m.id][criterion], limits[criterion])))
        projects.append(ProjectReview(id=m.id, kind=m.kind, title=m.title, url=m.url, languages=m.languages, stars=m.stars, signals=m.signals, scores=scores))

    def points(name: str, most: int) -> list[Point]:
        result = []
        for p in [p for x in found for p in getattr(x, name)]:
            cited = [every_ref[r] for r in dict.fromkeys(p.refs) if r in every_ref][:3]
            if cited and _true(everything, p.ko, p.en):
                result.append(Point(text=Text(ko=p.ko, en=p.en), evidence=cited))
        return result[:most]

    strengths, improvements = points("strengths", 3), points("improvements", 3)
    recommendations = points("recommendations", 5)
    standard = [p for p in _standard_recommendations(materials) if p.text.ko not in {r.text.ko for r in recommendations}]
    recommendations += standard[: 5 - len(recommendations)]
    numbers = [s for m in materials for s in rules[m.id].values()]
    summaries = [x for x in found if _true(everything, x.summary_ko, x.summary_en)]
    good = sum(s.status == "good" for m in materials for s in m.signals)
    total = sum(len(m.signals) for m in materials)
    summary = Text(ko=" ".join(x.summary_ko for x in summaries), en=" ".join(x.summary_en for x in summaries)) if summaries else Text(
        ko=f"프로젝트 {len(materials)}개를 검토했습니다. 확인한 {total}개 항목 중 {good}개가 좋습니다.",
        en=f"We reviewed {len(materials)} project(s). {good} of the {total} things we checked are good.")
    logger.info("portfolio_reviewed projects=%d accepted=%d of=%d", len(materials), accepted, sum(len(p.scores) for p in given.values()))
    return PortfolioReview(
        projects=projects, summary=summary, strengths=strengths or _standard_points(materials, "good"),
        improvements=improvements or _standard_points(materials, "missing"), recommendations=recommendations, coverage=coverage,
        rating=round(sum(numbers) / len(numbers), 2) if numbers else None, by_ai=accepted > 0)


def _true(sources: Sequence[str], *texts: str) -> bool:
    return all(t.strip() for t in texts) and not any(invented(t, sources, names=False) or mentions_protected(t) for t in texts)


async def review_portfolio(gateway: LLMGateway, materials: Sequence[Material], coverage: list[Coverage], posting: Posting | None) -> PortfolioReview:
    wanted = wanted_skills(posting)
    job = posting_text(posting) if posting else ""
    if not materials:
        return PortfolioReview(coverage=coverage, summary=Text(ko="읽을 수 있는 포트폴리오가 없었습니다.", en="There was no portfolio that we could read."))
    found: list[PortfolioRubric] = []
    # Pictures need the vision model, so the PDF gets its own call.
    for group in ([m for m in materials if not m.images], [m for m in materials if m.images]):
        if not group:
            continue
        user = f"JOB:\n{job or '(none given)'}\n\n" + "\n\n".join(_block(m) for m in group)
        if images := [i for m in group for i in m.images]:
            user += f"\n\nThe {len(images)} pictures are the pages of pdf1, in order: pdf1:p1, pdf1:p2, ..."
        try:
            found.append(await ask_json(gateway, RUBRIC_PROMPT, user, PortfolioRubric, max_tokens=9000, images=images))
        except LLMError as exc:
            logger.warning("portfolio_review_unavailable error=%s", type(exc).__name__)
    return _merge(materials, found, coverage, wanted, job)
