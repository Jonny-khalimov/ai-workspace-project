"""The match score. Plain arithmetic over the resume lines: no AI, so the same resume and the same
criteria always give the same score, and every point can be explained.

    total = required skills x 55% + preferred skills x 20% + years x 15% + education x 10%

A part that the posting does not ask for is left out, and the others share its weight. The weights
are settings. How a skill counts:
    1.0   named in 경력 or 프로젝트 (there is something to ask about)
    0.6   only listed in 보유기술 ("weak")
    0     not found, or the resume says it is missing ("Kubernetes 학습 예정")
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from core.career.schemas import (
    EDUCATION_ORDER,
    Component,
    EducationLevel,
    Evidence,
    Line,
    MatchResult,
    MatchStatus,
    Requirement,
    RequirementResult,
    Text,
)
from core.career.skills import canonical, mentions

STRONG = frozenset({"career", "projects"})
QUOTE_CHARS = 160
MAX_EVIDENCE = 3
NOT_YET = re.compile(r"학습\s*(?:예정|중)|공부\s*(?:예정|중)|배우고\s*싶|관심(?:이|을)?\s*(?:있|많|가)|경험\s*(?:은|이)?\s*(?:없|전무)|미경험|아직"
                      r"|want to learn|plan(?:ning)? to learn|currently learning|no experience|interested in", re.I)


@dataclass(frozen=True)
class Weights:
    required: float = 0.55
    preferred: float = 0.20
    experience: float = 0.15
    education: float = 0.10
    listed_only: float = 0.6


LABELS = {
    "required": Text(ko="필수 자격", en="Required (필수)"),
    "preferred": Text(ko="우대 사항", en="Preferred (우대)"),
    "experience": Text(ko="경력 기간", en="Years of experience (경력)"),
    "education": Text(ko="학력 요건", en="Education requirement (학력)"),
    "portfolio": Text(ko="포트폴리오", en="Portfolio (포트폴리오)"),
}
EDUCATION_LABELS: dict[EducationLevel, Text] = {
    "none": Text(ko="확인 안 됨", en="not found"), "highschool": Text(ko="고졸", en="high school"),
    "associate": Text(ko="전문학사", en="associate degree"), "bachelor": Text(ko="학사", en="bachelor's degree"),
    "master": Text(ko="석사", en="master's degree"), "doctor": Text(ko="박사", en="doctorate"),
}


def cite(line: Line) -> Evidence:
    return Evidence(ref=line.ref, quote=line.text[:QUOTE_CHARS], page=line.page)


# --- skills --------------------------------------------------------------------------------------


def skill_lines(lines: Sequence[Line], skill: str, aliases: Sequence[str] = ()) -> tuple[list[Line], list[Line]]:
    """(lines that show the skill in use, lines that only list it)."""
    used, listed = [], []
    for line in lines:
        if line.section in ("letter", "languages") or not mentions(line.text, skill, aliases):
            continue
        if NOT_YET.search(line.text):
            continue
        (used if line.section in STRONG else listed).append(line)
    return used, listed


def check_requirement(req: Requirement, lines: Sequence[Line], weights: Weights) -> RequirementResult:
    base = {"id": req.id, "text": req.text, "required": req.required, "weight": req.weight}
    if not req.skills:
        return RequirementResult(**base, status="unscored", score=None, note=Text(
            ko="자동으로 확인할 수 없는 항목이라 점수에 넣지 않았습니다. 직접 확인하세요.",
            en="Code cannot check this item, so it is not part of the score. Please check it yourself."))
    scores: dict[str, float] = {}
    evidence: list[Evidence] = []
    for skill in req.skills:
        used, listed = skill_lines(lines, skill, req.aliases.get(skill, ()))
        scores[skill] = 1.0 if used else weights.listed_only if listed else 0.0
        evidence += [cite(line) for line in (used or listed)[:MAX_EVIDENCE]]
    score = max(scores.values()) if req.match == "any" else sum(scores.values()) / len(scores)
    matched = [s for s, v in scores.items() if v > 0]
    missing = [s for s, v in scores.items() if v == 0] if req.match == "all" or not matched else []
    status: MatchStatus = "met" if score >= 0.99 else "missing" if score == 0 else "weak"
    if status == "met":
        note = Text(ko="경력이나 프로젝트에서 확인했습니다.", en="Found in the work experience or projects.")
    elif status == "missing":
        note = Text(ko="이력서에서 찾지 못했습니다.", en="Not found in the resume.")
    elif missing:
        note = Text(ko=f"일부만 확인했습니다. 없는 항목: {', '.join(missing)}", en=f"Only partly found. Missing: {', '.join(missing)}")
    else:
        note = Text(ko="기술 목록에만 있고, 사용한 경험은 보이지 않습니다.", en="Only listed as a skill; no experience of using it is shown.")
    unique = list({e.ref: e for e in evidence}.values())
    return RequirementResult(**base, status=status, score=round(score, 4), matched=matched, missing=missing,
                             evidence=unique[:MAX_EVIDENCE * 2], note=note)


# --- years ---------------------------------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_POINT = r"(?:(?P<{0}m1>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+)?(?P<{0}y>(?:19|20)\d{{2}})\s*(?:[년.\-/]\s*(?P<{0}m2>1[0-2]|0?[1-9])(?!\d)\s*월?\.?(?:\s*\d{{1,2}}\s*일?\.?)?|년)?"
_RANGE = re.compile(_POINT.format("a") + r"\s*(?:~|∼|–|—|-|to|부터)\s*(?:" + _POINT.format("b") + r"|(?P<now>현재|재직\s*중|재직|present|now|current))", re.I)


def date_ranges(text: str, today: date) -> list[tuple[int, int]]:
    """Every "2021.03 ~ 2024.02" as (first month, last month + 1), counted from year 0."""
    found = []
    for m in _RANGE.finditer(text):
        def month(side: str, default: int, m: re.Match[str] = m) -> int:
            name = m[f"{side}m1"]
            return _MONTHS[name[:3].lower()] if name else int(m[f"{side}m2"] or default)

        start = int(m["ay"]) * 12 + month("a", 1) - 1
        end = today.year * 12 + today.month if m["now"] else int(m["by"]) * 12 + month("b", 12)
        end = min(end, today.year * 12 + today.month)
        if start < end:
            found.append((start, end))
    return found


def years_of_experience(lines: Sequence[Line], today: date) -> tuple[float, list[Evidence]]:
    """Overlapping periods count once: a project inside a job does not add time."""
    ranges: list[tuple[int, int]] = []
    evidence: list[Evidence] = []
    for line in lines:
        if line.section == "career" and (found := date_ranges(line.text, today)):
            ranges += found
            evidence.append(cite(line))
    months, reached = 0, 0
    for start, end in sorted(ranges):
        if end > reached:
            months += end - max(start, reached)
            reached = end
    return round(months / 12, 1), evidence[:6]


# --- education -----------------------------------------------------------------------------------

_LEVELS: tuple[tuple[EducationLevel, re.Pattern[str]], ...] = (
    ("doctor", re.compile(r"박사|ph\.?\s?d|doctor", re.I)),
    ("master", re.compile(r"석사|master|\bm\.?s\.?c?\b|\bmba\b|\[대학원\]|대학원", re.I)),
    ("associate", re.compile(r"전문학사|초대졸|\[전문대학\]|전문대|associate", re.I)),
    ("bachelor", re.compile(r"(?<!전문)학사|bachelor|\bb\.?\s?(?:s|a|e|eng|sc)\.?\b|\[대학교\]|대학교|대학\s|대졸|university|college", re.I)),
    ("highschool", re.compile(r"고등학교|\[고등학교\]|고졸|high school", re.I)),
)
_UNFINISHED = re.compile(r"중퇴|자퇴|재학|휴학|수료|졸업\s*예정|in progress|expected|dropped out", re.I)


def education_of(text: str) -> EducationLevel:
    return next((level for level, pattern in _LEVELS if pattern.search(text)), "none")


def highest_education(lines: Sequence[Line]) -> tuple[EducationLevel, list[Evidence]]:
    """Finished degrees only. Which school it was plays no part."""
    best: EducationLevel = "none"
    evidence: list[Evidence] = []
    for line in lines:
        if line.section != "education":
            continue
        level = education_of(line.text)
        if _UNFINISHED.search(line.text) and level != "none":
            level = {"doctor": "master", "master": "bachelor", "bachelor": "highschool"}.get(level, "none")  # type: ignore[assignment]
        if EDUCATION_ORDER.index(level) > EDUCATION_ORDER.index(best):
            best, evidence = level, [cite(line)]
    return best, evidence


# --- total ---------------------------------------------------------------------------------------


def _skill_component(id_: str, results: list[RequirementResult]) -> tuple[float, Text, list[Evidence]] | None:
    scored = [r for r in results if r.score is not None and r.weight > 0]
    if not scored:
        return None
    score = sum((r.score or 0) * r.weight for r in scored) / sum(r.weight for r in scored)
    met = sum(r.status == "met" for r in scored)
    detail = Text(ko=f"{len(scored)}개 항목 중 {met}개 충족", en=f"{met} of {len(scored)} items met")
    return score, detail, [e for r in scored for e in r.evidence[:1]][:8]


_ABOUT_YEARS = re.compile(r"\d{1,2}\s*년|\d{1,2}\s*\+?\s*(?:or more\s+)?years", re.I)
_ABOUT_DEGREE = re.compile(r"학력|학위|학사|석사|박사|졸|degree|bachelor|master|ph\.?d", re.I)


def _covered_elsewhere(result: RequirementResult, components: Sequence[Component]) -> None:
    """"경력 3년 이상" has no skill, but the years are checked: show that result at the item too.
    Its score stays None, so nothing counts twice."""
    if result.status != "unscored":
        return
    for id_, pattern in (("experience", _ABOUT_YEARS), ("education", _ABOUT_DEGREE)):
        part = next((c for c in components if c.id == id_), None)
        if part and pattern.search(result.text):
            result.status = "met" if part.score >= 99.9 else "missing" if part.score == 0 else "weak"
            result.note, result.evidence = part.detail, part.evidence[:3]
            return


def match(
    requirements: Sequence[Requirement], lines: Sequence[Line], *, min_years: int | None, education: EducationLevel,
    today: date, weights: Weights | None = None, portfolio: tuple[float, float] | None = None,
) -> MatchResult:
    """`portfolio`: (rule rating 1-5, share of the total), only if HR added it to the criteria of an opening."""
    weights = weights or Weights()
    results = [check_requirement(r, lines, weights) for r in requirements]
    years, year_lines = years_of_experience(lines, today)
    level, level_lines = highest_education(lines)

    parts: list[tuple[str, float, float, Text, list[Evidence]]] = []
    for id_, weight, wanted in (("required", weights.required, True), ("preferred", weights.preferred, False)):
        if part := _skill_component(id_, [r for r in results if r.required is wanted]):
            parts.append((id_, weight, *part))
    if min_years:
        parts.append(("experience", weights.experience, min(years / min_years, 1.0),
                      Text(ko=f"요구 {min_years}년 이상, 이력서 {years:g}년", en=f"asked: {min_years}+ years, resume: {years:g} years"),
                      year_lines))
    if education != "none":
        enough = EDUCATION_ORDER.index(level) >= EDUCATION_ORDER.index(education)
        want, have = EDUCATION_LABELS[education], EDUCATION_LABELS[level]
        parts.append(("education", weights.education, 1.0 if enough else 0.0,
                      Text(ko=f"요구 {want.ko} 이상, 이력서 {have.ko}", en=f"asked: {want.en} or higher, resume: {have.en}"),
                      level_lines))
    if portfolio is not None and portfolio[1] > 0:
        rating, share = portfolio
        # "20%" means 20% of the total, whatever the other parts add up to.
        weight = share * sum(p[1] for p in parts) / (1 - share) if parts else 1.0
        parts.append(("portfolio", weight, max(0.0, min(1.0, (rating - 1) / 4)),
                      Text(ko=f"포트폴리오 평균 {rating:.1f} / 5", en=f"portfolio average {rating:.1f} / 5"), []))

    whole = sum(p[1] for p in parts)
    components = [
        Component(id=id_, label=LABELS[id_], score=round(score * 100, 1), weight=round(weight / whole, 4),  # type: ignore[arg-type]
                  points=round(score * 100 * weight / whole, 2), detail=detail, evidence=evidence)
        for id_, weight, score, detail, evidence in parts
    ] if whole > 0 else []
    for result in results:
        _covered_elsewhere(result, components)
    total = round(sum(s * w for _, w, s, _, _ in parts) / whole * 100, 1) if whole > 0 else 0.0
    return MatchResult(total=total, components=components, requirements=results, years=years, education=level)


def normalize_skills(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(c for n in names if (c := canonical(n))))
