"""Skill names -> one canonical name: 리액트 = React.js = React.

Two sources of names:
  1. data/skills.json, a curated list. A person wrote it, so it always wins.
  2. For a skill that is not in the list, the model that reads the job posting may suggest other
     names. `safe_aliases` checks them: a suggestion may never take over a name we already know
     ("Spring" as another name for "Spring Cloud" would give points for the wrong skill).

Matching is plain text search with word borders, so "Java" is not found in "JavaScript", and Korean
particles may follow a name ("리액트를", "Docker로").
"""

import json
import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).parent / "data" / "skills.json"
MAX_ALIASES = 5
# Too general to say anything about one skill.
_GENERIC = frozenset({"개발", "경험", "언어", "프레임워크", "서버", "백엔드", "프론트엔드", "데이터", "클라우드", "도구", "기술",
                      "development", "experience", "language", "framework", "server", "backend", "frontend", "data",
                      "cloud", "tool", "tools", "database", "api", "web", "app", "software", "engineer"})


def fold(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()


@lru_cache
def known_skills() -> dict[str, tuple[str, ...]]:
    """Canonical name -> every way to write it (folded)."""
    raw: dict[str, list[str]] = json.loads(PATH.read_text(encoding="utf-8"))
    return {name: tuple(dict.fromkeys([fold(name), *(fold(a) for a in aliases)])) for name, aliases in raw.items()}


@lru_cache
def _by_alias() -> dict[str, str]:
    return {alias: name for name, aliases in known_skills().items() for alias in aliases}


def canonical(name: str) -> str:
    """The curated name, or the cleaned-up input for a skill we do not know."""
    return _by_alias().get(fold(name)) or re.sub(r"\s+", " ", name).strip()


def is_known(name: str) -> bool:
    return fold(name) in _by_alias()


@lru_cache(maxsize=4096)
def _pattern(alias: str, cased: bool = False) -> re.Pattern[str]:
    # A border on both sides ("go" is not in "google", "c" is not "c++"). Hangul may follow directly,
    # because Korean particles are written without a space ("Docker로", "스프링을").
    body = re.escape(alias).replace(r"\ ", r"[\s\-]?")
    not_a_verb = r"(?!\s+(?:to|for|through|with|in)\b)" if cased else ""
    return re.compile(rf"(?<![0-9A-Za-z가-힣+#]){body}(?![0-9A-Za-z+#]){not_a_verb}")


# Also normal English words: only the capitalized form is the skill ("Go", not "go to market").
_CASED = frozenset({"Go", "Swift", "Express", "Excel", "Rust", "React", "Flask", "Spring", "Oracle"})


# Another skill whose name starts with this one: 자바 is not in 자바스크립트.
_HIDDEN_IN = {"React": "React Native", "Java": "JavaScript"}


def mentions(text: str, skill: str, extra: Iterable[str] = ()) -> bool:
    """Is this skill named in the text? `extra`: checked alias suggestions for an unknown skill."""
    name = canonical(skill)
    folded = fold(text)
    if name in _HIDDEN_IN:
        for alias in known_skills()[_HIDDEN_IN[name]]:
            folded = _pattern(alias).sub(" ", folded)
    names = [*known_skills().get(name, (fold(skill),)), *(fold(e) for e in extra)]
    if name in _CASED:
        names.remove(fold(name))
        original = re.sub(r"(?i)react[\s-]native", " ", unicodedata.normalize("NFKC", text))
        if any(_pattern(form, cased=True).search(original) for form in (name, name.upper())):
            return True
        # Inside a list of skills ("java, spring, react") the small letters are clear enough.
        if re.search(rf"(?:^|[,/|·])\s*{re.escape(fold(name))}\s*(?:$|[,/|·])", folded):
            return True
    return any(_pattern(a).search(folded) for a in names if a)


def find_skills(text: str) -> set[str]:
    """Every curated skill that the text names."""
    return {name for name in known_skills() if mentions(text, name)}


def safe_aliases(skill: str, suggested: Iterable[str]) -> list[str]:
    """The suggestions we accept for a skill that is not in the curated file."""
    if is_known(skill):
        return []  # the curated names are enough
    own = fold(skill)
    accepted: list[str] = []
    for raw in suggested:
        alias = fold(raw)
        if not 2 <= len(alias) <= 40 or alias == own or alias in _GENERIC or is_known(alias):
            continue
        if alias not in accepted:
            accepted.append(alias)
    return accepted[:MAX_ALIASES]
