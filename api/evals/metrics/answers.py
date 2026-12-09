"""Answer metrics that need NO LLM: key facts, citation recall, citation pairs, language, refusal.

correctness (deterministic part)  share of key facts present in the answer (numbers by value).
citation recall                   share of gold sources that the answer cites at least once.
citation precision                share of (sentence, cited source) pairs where the source really
                                  supports the sentence; the "supports?" check is done by the judge,
                                  this module only finds the pairs.
language match                    the answer is written in the question's language.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from core.rag.prompt import NOT_FOUND_EN, NOT_FOUND_KO, detect_language
from evals.gold import chunk_matches, compact, fact_present
from evals.schema import GoldSource

_MARKERS = re.compile(r"(?:\[\s*\d{1,3}(?:\s*,\s*\d{1,3})*\s*\])+")
_NUMS = re.compile(r"\d{1,3}")
# Sentence end: . ! ? 。 or a newline, optionally followed by closing markers like "[1]".
_SENTENCE = re.compile(r"[^.!?。\n]+(?:[.!?。]+)?(?:\s*(?:\[\s*\d{1,3}(?:\s*,\s*\d{1,3})*\s*\])+)?", re.UNICODE)


def key_fact_score(facts: Sequence[str], answer: str) -> float | None:
    if not facts:
        return None
    return round(sum(fact_present(f, answer) for f in facts) / len(facts), 4)


@dataclass(frozen=True)
class CitedSource:
    n: int
    document_title: str
    heading_path: list[str]
    content: str = ""


def citation_recall(citations: Sequence[CitedSource], golds: Sequence[GoldSource]) -> float | None:
    if not golds:
        return None
    cited = sum(any(chunk_matches(c.document_title, c.heading_path, g) for c in citations) for g in golds)
    return round(cited / len(golds), 4)


@dataclass(frozen=True)
class CitationPair:
    sentence: str  # without its markers
    n: int  # the citation number shown in the final answer


def citation_pairs(answer: str) -> list[CitationPair]:
    """Every (sentence, cited number) pair. "연차는 15일입니다[1][2]." -> two pairs.
    A marker at the very start of a line belongs to the text that follows it."""
    pairs: list[CitationPair] = []
    for match in _SENTENCE.finditer(answer):
        piece = match.group(0)
        numbers = [int(n) for m in _MARKERS.finditer(piece) for n in _NUMS.findall(m.group(0))]
        text = _MARKERS.sub("", piece).strip(" \t-*•")
        if not numbers or not text:
            continue
        for n in dict.fromkeys(numbers):  # unique, in order
            pairs.append(CitationPair(text, n))
    return pairs


def citation_precision(supported: Sequence[bool]) -> float | None:
    return round(sum(supported) / len(supported), 4) if supported else None


def language_match(question: str, answer: str) -> bool:
    """detect_language is the same rule the app uses to pick the answer language."""
    return detect_language(question) == detect_language(answer)


def is_refusal(status: str | None, answer: str) -> bool:
    """The answer service's not-found path, or the model saying the same sentence itself."""
    if status == "not_found":
        return True
    text = compact(answer)
    return compact(NOT_FOUND_KO) in text or compact(NOT_FOUND_EN) in text
