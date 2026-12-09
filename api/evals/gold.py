"""Gold matching: is this retrieved chunk the place where the answer is written?

A chunk counts as gold if its DOCUMENT TITLE equals the gold document AND its heading path
points at the gold section:
  - "제10조" / "부칙 제1조": the same exact-article rule as search's article boost
    (제1조 != 제12조, 부칙 제1조 != 제1조), plus merged ranges "제1조(목적) ~ 제3조(정의)"
    (CHUNK_MERGE_SMALL_ARTICLES=true) contain every article from 1 to 3;
  - any other heading ("경조금", "3. 첫 주에 할 일"): a heading in the path that equals it
    (ignoring spaces), or that starts with it ("3." matches "3. 첫 주에 할 일").

Key facts: numbers are compared as VALUES ("1,000,000원" = "100만 원" = "1000000"), other text
as a substring without spaces.
"""

import re
from collections.abc import Sequence

from core.retrieval.fusion import matches_ref
from core.retrieval.query import ArticleRef, find_refs
from evals.schema import GoldSource

_RANGE_ARTICLE = re.compile(r"제\s*(\d+)\s*조")


def compact(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _in_range(heading_path: Sequence[str], ref: ArticleRef, addenda: bool) -> bool:
    """'제1조(목적) ~ 제3조(정의)' (merged chunk) contains 제1조, 제2조 and 제3조."""
    in_addenda = any(compact(h).startswith("부칙") for h in heading_path)
    if in_addenda != addenda or ref.kind != "article" or ref.sub is not None:
        return False
    for heading in heading_path:
        if " ~ " not in heading:
            continue
        numbers = [int(n) for n in _RANGE_ARTICLE.findall(heading)]
        if len(numbers) >= 2 and numbers[0] <= ref.number <= numbers[-1]:
            return True
    return False


def section_matches(heading_path: Sequence[str], section: str) -> bool:
    if not section.strip():
        return True
    refs = find_refs(section)
    if refs.articles:
        return all(
            matches_ref(heading_path, ref, refs.addenda) or _in_range(heading_path, ref, refs.addenda)
            for ref in refs.articles
        )
    wanted = compact(section)
    return any(compact(h) == wanted or compact(h).startswith(wanted) for h in heading_path)


def chunk_matches(document_title: str, heading_path: Sequence[str], gold: GoldSource) -> bool:
    title = compact(document_title)
    return any(title == compact(d) for d in gold.documents) and section_matches(heading_path, gold.section)


def matching_gold(document_title: str, heading_path: Sequence[str], golds: Sequence[GoldSource]) -> list[int]:
    """Indexes of the gold sources this chunk matches."""
    return [i for i, g in enumerate(golds) if chunk_matches(document_title, heading_path, g)]


# --- key facts --------------------------------------------------------------------------

_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(억|만|천)?")
_UNITS = {"억": 100_000_000, "만": 10_000, "천": 1_000, None: 1}


def numbers_in(text: str) -> set[float]:
    """Numeric VALUES in a text. '1만 2천 원' -> {12000}, '100만 원' -> {1000000},
    '1,000,000원' -> {1000000}, '12자' -> {12}. A run like '1만 2천' is summed into one value
    (and its parts are kept too, so '1만' alone still matches 10000)."""
    values: set[float] = set()
    total, last_end = 0.0, -1
    for match in _NUMBER.finditer(text):
        raw, unit = match.group(1).replace(",", ""), match.group(2)
        try:
            value = float(raw) * _UNITS[unit]
        except ValueError:
            continue
        values.add(value)
        joined = unit is not None and total and text[last_end:match.start()].strip() == ""
        total = total + value if joined else value
        if unit is not None:
            values.add(total)
        last_end = match.end()
    return values


def fact_present(fact: str, answer: str) -> bool:
    """True if ANY alternative of 'A|B' is in the answer. Facts with digits compare by value
    (all numbers of the fact must appear), other facts as a substring ignoring spaces/case."""
    for alternative in (a.strip() for a in fact.split("|")):
        if not alternative:
            continue
        wanted = numbers_in(alternative)
        if wanted:
            if wanted <= numbers_in(answer):
                return True
        elif compact(alternative) in compact(answer):
            return True
    return False


def fact_in_text(fact: str, text: str) -> bool:
    """Used to VALIDATE drafted items: the fact must be written in the gold text itself."""
    return fact_present(fact, text)
