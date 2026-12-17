"""Deterministic signals: what code can see in a project without any AI.

Each one has evidence (a path, a README heading, a link) and a fixed meaning, so two identical
projects always get identical signals, whoever owns them.
"""

import re
from collections.abc import Sequence

from core.career.portfolio.schemas import CRITERIA, Criterion, Material, Signal, SignalStatus
from core.career.schemas import Evidence, Text
from core.career.skills import find_skills

TEST = re.compile(r"(?:^|/)(?:tests?|__tests__|specs?|e2e)/|(?:^|/)test_[^/]+\.py$|\.(?:test|spec)\.[jt]sx?$|_test\.(?:go|py)$|Tests?\.(?:java|kt|cs)$", re.I)
CI = re.compile(r"^\.github/workflows/.+\.ya?ml$|^\.gitlab-ci\.yml$|^Jenkinsfile$|^\.circleci/|^azure-pipelines\.yml$|^bitbucket-pipelines\.yml$", re.I)
README = re.compile(r"^readme(?:\.[a-z]{2,3})?(?:\.(?:md|markdown|rst|txt))?$", re.I)
LICENSE = re.compile(r"^(?:licen[sc]e|copying)(?:\.[a-z]+)?$", re.I)
DOCS = re.compile(r"^docs?/.+|^(?:contributing|architecture|changelog)(?:\.[a-z]+)?$", re.I)
SOURCE = re.compile(r"\.(?:py|[jt]sx?|java|kt|go|rs|rb|php|cs|cpp|cc|c|swift|dart|vue|svelte|scala|sql|ipynb)$", re.I)
NOISE = re.compile(r"(?:^|/)(?:node_modules|vendor|dist|build|\.venv|venv|__pycache__|migrations|generated)/|\.min\.js$|lock", re.I)

_SETUP = re.compile(r"^#{1,4}.*(?:설치|실행|시작|사용\s*방법|setup|install|getting started|quick ?start|run|usage)|```[a-z]*\n[^`]*(?:npm |pnpm |yarn |pip |uv |docker |git clone|gradlew|go run|cargo )", re.I | re.M)
_PICTURE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\b", re.I)
_BADGE = re.compile(r"!\[[^\]]*\]\([^)]*(?:shields\.io|badge)[^)]*\)", re.I)
_STACK = re.compile(r"^#{1,4}.*(?:기술\s*스택|사용\s*기술|tech(?:nology)?\s*stack|built with|stack)", re.I | re.M)
_DEMO = re.compile(r"(?:demo|데모|live|배포|서비스\s*주소|시연)[^\n]{0,60}?(https?://[^\s)\]>\"']+)|\[(?:[^\]]*(?:demo|데모|live)[^\]]*)\]\((https?://[^\s)]+)\)", re.I)
_LINK = re.compile(r"https?://[^\s)\]>\"'`]+")


def _signal(id_: str, status: SignalStatus, ko: str, en: str, *evidence: Evidence) -> Signal:
    return Signal(id=id_, status=status, note=Text(ko=ko, en=en), evidence=list(evidence))  # type: ignore[arg-type]


def demo_link(readme: str, homepage: str) -> str | None:
    if homepage.startswith(("http://", "https://")):
        return homepage
    match = _DEMO.search(readme)
    return (match[1] or match[2]).rstrip(".,") if match else None


def readme_links(readme: str, limit: int) -> list[str]:
    """Links worth checking: no badges and no examples such as http://localhost:3000."""
    found = []
    for url in dict.fromkeys(u.rstrip(".,;:") for u in _LINK.findall(readme)):
        if not re.search(r"shields\.io|badge|localhost|127\.0\.0\.1|example\.(?:com|org)(?:/|$)|\$\{|<", url, re.I):
            found.append(url)
    return found[:limit]


def repo_signals(id_: str, paths: Sequence[str], readme_path: str | None, readme: str, *, has_license: bool, commits: int | None,
                 owner_share: float | None, demo: str | None, demo_works: bool | None, broken: Sequence[str], checked: int) -> list[Signal]:
    """`demo_works`: True / False / None (could not be checked)."""

    def path(p: str) -> Evidence:
        return Evidence(ref=f"{id_}:{p}", quote=p)

    readme_evidence = path(readme_path) if readme_path else None
    cited = [readme_evidence] if readme_evidence else []
    signals = []
    if not readme.strip():
        signals.append(_signal("readme", "missing", "README가 없거나 비어 있습니다.", "There is no README, or it is empty."))
    else:
        prose = re.sub(r"[#>*`|\-]|!\[[^\]]*\]\([^)]*\)|https?://\S+", " ", readme)
        enough = len(re.sub(r"\s+", " ", prose).strip()) >= 200
        signals.append(_signal("readme", "good" if enough else "partial",
                               "README가 프로젝트의 목적을 설명합니다." if enough else "README가 짧아서 목적을 알기 어렵습니다.",
                               "The README explains what the project is for." if enough else "The README is short, so the purpose is hard to see.", *cited))
        setup = bool(_SETUP.search(readme))
        signals.append(_signal("setup", "good" if setup else "missing", "설치와 실행 방법이 있습니다." if setup else "설치와 실행 방법이 없습니다.",
                               "It says how to install and run it." if setup else "It does not say how to install or run it.", *cited))
        pictures = len(_PICTURE.findall(readme)) - len(_BADGE.findall(readme))
        signals.append(_signal("screenshots", "good" if pictures > 0 else "missing", "화면 이미지가 있습니다." if pictures > 0 else "화면 이미지가 없습니다.",
                               "It has screenshots or pictures." if pictures > 0 else "It has no screenshots.", *cited))
        stack = bool(_STACK.search(readme)) or len(find_skills(readme)) >= 2
        signals.append(_signal("tech_stack", "good" if stack else "missing", "사용한 기술이 적혀 있습니다." if stack else "사용한 기술이 적혀 있지 않습니다.",
                               "It names the technologies used." if stack else "It does not name the technologies used.", *cited))
    tests = [p for p in paths if TEST.search(p) and not NOISE.search(p)]
    signals.append(_signal("tests", "good" if tests else "missing", f"테스트 파일 {len(tests)}개를 찾았습니다." if tests else "테스트 파일을 찾지 못했습니다.",
                           f"Found {len(tests)} test file(s)." if tests else "Found no test files.", *map(path, tests[:2])))
    ci = [p for p in paths if CI.search(p)]
    signals.append(_signal("ci", "good" if ci else "missing", "자동 검사(CI) 설정이 있습니다." if ci else "자동 검사(CI) 설정이 없습니다.",
                           "It has automatic checks (CI)." if ci else "It has no automatic checks (CI).", *map(path, ci[:2])))
    if demo is None:
        signals.append(_signal("demo", "missing", "배포된 데모 링크가 없습니다.", "There is no link to a live demo."))
    else:
        link = Evidence(ref=f"{id_}:demo", quote="demo link")
        signals.append(_signal(
            "demo", "unknown" if demo_works is None else "good" if demo_works else "partial",
            "데모 링크가 있지만 확인할 수 없었습니다." if demo_works is None else "데모 링크가 열립니다." if demo_works else "데모 링크가 열리지 않습니다.",
            "There is a demo link, but we could not check it." if demo_works is None else "The demo link opens." if demo_works else "The demo link does not open.", link))
    signals.append(_signal("license", "good" if has_license else "missing", "라이선스가 있습니다." if has_license else "라이선스가 없습니다.",
                           "It has a license." if has_license else "It has no license.", *[path(p) for p in paths if LICENSE.match(p)][:1]))
    if commits is None:
        signals.append(_signal("activity", "unknown", "커밋 기록을 읽지 못했습니다.", "The commit history could not be read."))
    else:
        shown = "100+" if commits >= 100 else str(commits)
        share = f" (계정 주인의 커밋 {owner_share:.0%})" if owner_share is not None and commits else ""
        share_en = f" ({owner_share:.0%} by the owner of the account)" if owner_share is not None and commits else ""
        signals.append(_signal("activity", "good" if commits >= 20 else "partial" if commits else "missing",
                               f"최근 12개월 커밋 {shown}개{share}", f"{shown} commits in the last 12 months{share_en}", Evidence(ref=f"{id_}:commits", quote=f"{shown} commits")))
    docs = [p for p in paths if DOCS.match(p)]
    long = len(readme) >= 1500
    signals.append(_signal("docs", "good" if docs else "partial" if long else "missing",
                           "별도 문서가 있습니다." if docs else "README가 자세합니다." if long else "추가 문서가 없습니다.",
                           "It has separate documentation." if docs else "The README is detailed." if long else "It has no further documentation.", *map(path, docs[:2])))
    if checked:
        signals.append(_signal("links", "partial" if broken else "good", f"README 링크 {checked}개 중 {len(broken)}개가 열리지 않습니다." if broken else f"확인한 README 링크 {checked}개가 모두 열립니다.",
                               f"{len(broken)} of {checked} README links do not open." if broken else f"All {checked} README links we checked open.",
                               *[Evidence(ref=f"{id_}:{readme_path}", quote=b[:120]) for b in broken[:3]]))
    return signals


def _points(m: Material, *ids: str) -> int:
    return sum(2 if m.signal(i) == "good" else 1 if m.signal(i) == "partial" else 0 for i in ids)  # type: ignore[arg-type]


def rule_scores(m: Material, wanted: frozenset[str]) -> dict[Criterion, int]:
    """1-5 for every criterion from the signals alone. Used when the AI gives no valid score, and for
    the rating that HR may add to a ranking."""
    everything = "\n".join(m.texts.values()) + " " + " ".join(m.languages)
    own = find_skills(everything)
    relevance = 3 if not wanted else 1 + round(4 * min(1.0, len(own & wanted) / min(len(wanted), 4)))
    numbers = len(re.findall(r"\d+(?:\.\d+)?\s*(?:%|배|초|분|ms|명|건|users|x\b|times)", everything, re.I))
    impact = min(5, 1 + (m.signal("readme") == "good" or m.kind != "repo") * 2 + min(2, numbers))
    if m.kind == "repo":
        scores = {
            "impact": impact, "depth": min(5, 1 + (m.files >= 10) + (m.files >= 30) + (m.signal("tests") == "good") + (m.signal("ci") == "good")),
            "relevance": relevance, "documentation": min(5, 1 + _points(m, "readme", "setup", "screenshots", "tech_stack", "docs") // 2),
            "completeness": min(5, 1 + _points(m, "tests", "ci", "demo", "license") // 2),
            "ownership": 3 if m.owner_share is None else 5 if m.owner_share >= 0.6 else 4 if m.owner_share >= 0.3 else 2,
        }  # fmt: skip
    else:
        role = bool(re.search(r"역할|담당|기여|my role|i (?:built|designed|led|wrote)|responsible", everything, re.I))
        rich = len(everything) >= 1200 or len(m.images) >= 5
        scores = {"impact": impact, "depth": 3 if rich else 2, "relevance": relevance, "documentation": 4 if rich else 3,
                  "completeness": 3 if rich else 2, "ownership": 4 if role else 2}
    return {c: int(scores[c]) for c in CRITERIA}


def caps(m: Material) -> dict[Criterion, int]:
    """The most that the AI may give. No README cannot be "well documented", however nice the code is."""
    if m.kind != "repo":
        return dict.fromkeys(CRITERIA, 5)
    readme = m.signal("readme")
    return {
        "impact": 2 if readme == "missing" else 5, "depth": 5, "relevance": 5,
        "documentation": 1 if readme == "missing" else 4 if "missing" in (m.signal("setup"), m.signal("screenshots")) else 5,
        "completeness": 2 + sum(m.signal(i) == "good" for i in ("tests", "ci", "demo")), "ownership": 5,
    }  # type: ignore[dict-item]
