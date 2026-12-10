"""Suggested questions for an empty chat, made from heading titles. No LLM call.

    "제10조(연차휴가)"   -> "제10조(연차휴가)에 대해 알려줘"
    "3. 출장비 정산"      -> "출장비 정산에 대해 알려줘"

Article headings (제N조) come first because they make the most precise questions. Picks are
spread over the list, so four suggestions don't all come from the first page.

English mode (Feature 2), still without an LLM: the HR glossary translates known terms and
articles get their label:  "제10조(연차휴가)" -> "Tell me about Article 10 (제10조) (annual paid leave)".
"""

import re
from collections.abc import Sequence

from core.translation.glossary import Glossary
from core.translation.languages import ENGLISH
from core.translation.structure import enforce_article_label

ARTICLE = re.compile(r"^제\s*\d+\s*조")
# Leading numbering like "1.", "1)", "(1)", "가.", "①", "Ⅰ." that reads badly in a question.
NUMBERING = re.compile(r"^(?:\(?\d{1,3}[.)]|\(\d{1,3}\)|[가-힣][.)]|[①-⑳]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.)\s*")
CHAPTER = re.compile(r"^제\s*\d+\s*(?:장|편|절)\b")
MIN_CHARS, MAX_CHARS = 2, 30


def clean_heading(heading: str) -> str | None:
    text = " ".join(heading.split())
    if not ARTICLE.match(text):
        text = NUMBERING.sub("", text).strip()
    if not (MIN_CHARS <= len(text) <= MAX_CHARS) or CHAPTER.match(text):
        return None  # too short/long, or a chapter title ("제3장 휴가") that is too broad
    return text


def spread[T](items: Sequence[T], k: int) -> list[T]:
    """k items evenly spaced over the list (all of them if there are k or fewer)."""
    if k <= 0:
        return []
    if len(items) <= k:
        return list(items)
    step = len(items) / k
    return [items[int(i * step)] for i in range(k)]


def english_heading(heading: str) -> str:
    """Glossary terms replaced (longest first) and the article label in front."""
    text = heading
    for term in Glossary.for_language("en").find(heading):
        text = text.replace(term.source, term.target)
    rest = ARTICLE.sub("", text, count=1).strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = f"({rest[1:-1].strip()})"
    return enforce_article_label(heading, rest, ENGLISH) if ARTICLE.match(heading) else text


def suggest_questions(
    headings: Sequence[str], titles: Sequence[str] = (), limit: int = 4, language: str = "ko"
) -> list[str]:
    """`headings`: the deepest heading of each chunk, in document order. `titles`: document
    titles (a heading equal to the title is not a useful question)."""
    skip = {" ".join(t.split()) for t in titles}
    seen: set[str] = set()
    articles: list[str] = []
    others: list[str] = []
    for heading in headings:
        text = clean_heading(heading)
        if text is None or text in seen or text in skip:
            continue
        seen.add(text)
        (articles if ARTICLE.match(text) else others).append(text)
    picked = spread(articles, limit)
    picked += spread(others, limit - len(picked))
    if language == "en":
        return [f"Tell me about {english_heading(h)}" for h in picked]
    return [f"{h}에 대해 알려줘" for h in picked]
