"""Citation post-processing (shared core).

The model writes markers like [1], [1][3] or [1, 3] after sentences. After the answer is
complete we:
  1. keep only markers that point at a source that was really sent (an invented [9] is removed),
  2. renumber them 1..k in order of FIRST USE, so the reader sees [1] first, then [2], ...,
  3. build the citation list the frontend needs (chunk, document, heading path, pages, snippet),
  4. flag answers that have no valid citation at all as "uncited".
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel

from core.rag.prompt import PromptSource
from core.retrieval.meeting import MeetingRef

# [1]  [1,2]  [1, 2]  (full-width ［1］ and lenticular 【1】, which some models write, are
# normalized first). [1][2] = two matches.
_MARKER = re.compile(r"\[\s*(\d{1,3}(?:\s*,\s*\d{1,3})*)\s*\]")
# gpt-oss sometimes writes its native style "[2†L1-L3]" (source 2, lines 1-3): keep the number.
_DAGGER = re.compile(r"\[(\d{1,3})†[^\]\n]{0,30}\]")
_BRACKETS = str.maketrans({"［": "[", "］": "]", "【": "[", "】": "]", "〔": "[", "〕": "]"})
SNIPPET_CHARS = 200


class Citation(BaseModel):
    n: int  # the number shown in the final answer (1..k)
    chunk_id: UUID
    document_id: UUID
    document_title: str
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    snippet: str
    meeting: MeetingRef | None = None  # a moment in a recording instead of a page


@dataclass(frozen=True)
class CitationResult:
    text: str  # the answer with markers renumbered (and invalid ones removed)
    citations: list[Citation]  # in order of n
    mapping: dict[int, int]  # source number sent to the model -> number shown
    invalid: list[int]  # markers that pointed at no source
    uncited: bool  # no valid citation at all


def snippet(text: str, max_chars: int = SNIPPET_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= max_chars else flat[:max_chars].rstrip() + "…"


def citation_for(source: PromptSource, n: int) -> Citation:
    return Citation(
        n=n,
        chunk_id=source.chunk_id,
        document_id=source.document_id,
        document_title=source.document_title,
        heading_path=source.heading_path,
        page_start=source.page_start,
        page_end=source.page_end,
        snippet=snippet(source.content),
        meeting=source.meeting,
    )


def parse_markers(text: str) -> list[list[int]]:
    """Every marker group in order: "a [1][3] b [2, 4]" -> [[1], [3], [2, 4]]."""
    return [[int(n) for n in m.group(1).split(",")] for m in _MARKER.finditer(_normalize(text))]


def _normalize(text: str) -> str:
    return _DAGGER.sub(r"[\1]", text.translate(_BRACKETS))


def process_citations(text: str, sources: Sequence[PromptSource]) -> CitationResult:
    by_number = {s.n: s for s in sources}
    mapping: dict[int, int] = {}
    invalid: list[int] = []

    def replace(match: re.Match[str]) -> str:
        shown: list[int] = []
        for old in (int(n) for n in match.group(1).split(",")):
            if old not in by_number:
                invalid.append(old)
                continue
            new = mapping.setdefault(old, len(mapping) + 1)
            if new not in shown:
                shown.append(new)
        return "".join(f"[{n}]" for n in shown)

    renumbered = _MARKER.sub(replace, _normalize(text))
    # A removed marker can leave "15일 ." behind: drop the space before punctuation.
    renumbered = re.sub(r"[ \t]+(?=[.,!?。、])", "", renumbered) if invalid else renumbered
    citations = [citation_for(by_number[old], new) for old, new in sorted(mapping.items(), key=lambda kv: kv[1])]
    return CitationResult(
        text=renumbered.strip(),
        citations=citations,
        mapping=mapping,
        invalid=invalid,
        uncited=not citations,
    )
