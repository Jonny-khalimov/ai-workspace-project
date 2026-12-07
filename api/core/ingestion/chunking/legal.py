"""Korean legal/regulation structure: 제N편 > 제N장 > 제N절 > 제N조, and 부칙.

Company rules (취업규칙, 인사규정) and laws use this numbering. A parser often
shows "제12조(연차휴가) ① ..." as an ordinary paragraph, so we detect it in the
text itself and treat it as a section boundary.
"""

import re
from dataclasses import dataclass

# Section levels used by the chunker. Non-legal headings use their own level
# from the parser (Title = 0, Heading 1 = 1, ...), which fits around these.
LEVEL_PART = 1  # 편
LEVEL_CHAPTER = 2  # 장 (and 부칙, which closes the chapters)
LEVEL_SECTION = 3  # 절
LEVEL_ARTICLE = 4  # 조

_ARTICLE = re.compile(r"^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?:\s*\(([^()]{1,40})\))?")
# "제12조에 따라", "제12조의 규정" are REFERENCES to an article, not the start of one.
_REFERENCE = re.compile(r"^\s*(?:에|의\s|를|을|은|는|이|가|와|과|및|부터|까지|에서|에게|로|으로|내지|·|,|~)")
_STRUCTURE = re.compile(r"^제\s*(\d+)\s*(편|장|절)(?:\s+(.{1,40}))?$")
_SUPPLEMENTARY = re.compile(r"^부\s*칙(?:\s*[<(\[].{0,30}[>)\]])?$")
_LEVELS = {"편": LEVEL_PART, "장": LEVEL_CHAPTER, "절": LEVEL_SECTION}


@dataclass(frozen=True)
class LegalMarker:
    level: int
    label: str  # e.g. "제3장 휴가", "제12조(연차휴가)", "부칙"


def article_marker(text: str) -> LegalMarker | None:
    """'제12조(연차휴가) ① 회사는…' -> 제12조(연차휴가). None for references like '제12조에 따라'."""
    stripped = text.strip()
    match = _ARTICLE.match(stripped)
    if not match:
        return None
    number, sub, title = match.groups()
    if title is None and _REFERENCE.match(stripped[match.end() :]):
        return None
    label = f"제{number}조" + (f"의{sub}" if sub else "") + (f"({title.strip()})" if title else "")
    return LegalMarker(LEVEL_ARTICLE, label)


def structure_marker(text: str) -> LegalMarker | None:
    """A whole line that is only a 편/장/절 title or 부칙: '제3장 휴가 및 경비', '부칙'."""
    stripped = " ".join(text.split())
    if _SUPPLEMENTARY.match(stripped):
        return LegalMarker(LEVEL_CHAPTER, stripped)
    match = _STRUCTURE.match(stripped)
    if not match:
        return None
    return LegalMarker(_LEVELS[match.group(2)], stripped)


def heading_marker(text: str) -> LegalMarker | None:
    """For text the parser already marked as a heading: its legal level, if any."""
    structure = structure_marker(text)
    if structure:
        return structure
    article = article_marker(text)
    return LegalMarker(article.level, " ".join(text.split())) if article else None
