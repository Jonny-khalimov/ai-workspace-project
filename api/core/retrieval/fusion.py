"""Stage 3 of search: combine the keyword and vector lists (shared core, pure functions).

- Reciprocal Rank Fusion (RRF): uses RANKS, not raw scores, because ts_rank_cd and cosine
  similarity live on different scales and cannot be added directly.
- Article boost: a query that names 제12조 puts the chunks of exactly that article first.
- Near-duplicate removal and a per-document soft cap, for diversity.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from core.retrieval.meeting import MeetingRef
from core.retrieval.query import ArticleRef, QueryRefs


@dataclass
class Candidate:
    """One chunk moving through the pipeline. Scores are filled in stage by stage."""

    chunk_id: UUID
    document_id: UUID
    document_title: str
    heading_path: list[str]
    chunk_index: int
    chunk_type: str
    content: str
    page_start: int | None = None
    page_end: int | None = None
    content_morphs: str = ""  # the Kiwi terms in the keyword index
    keyword_rank: int | None = None  # 1 = best
    keyword_score: float | None = None  # ts_rank_cd
    vector_rank: int | None = None
    vector_similarity: float | None = None  # 1 - cosine distance
    rrf: float = 0.0  # includes the article boost
    boosted: bool = False
    rerank: float | None = None  # 0-10
    rerank_reason: str | None = None
    injection_flagged: bool = False  # Step 11: Prompt Guard flagged this chunk
    injection_scanned: bool = True  # False = not scanned yet (or the guard was unavailable)
    meeting: MeetingRef | None = None  # Feature 3: set for chunks of a meeting

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Candidate":
        return cls(
            chunk_id=row["id"],
            document_id=row["document_id"],
            document_title=row["title"],
            heading_path=list(row["heading_path"] or []),
            chunk_index=row["chunk_index"],
            chunk_type=row["chunk_type"],
            content=row["content"],
            page_start=row["page_start"],
            page_end=row["page_end"],
            content_morphs=row.get("content_morphs") or "",
            injection_flagged=bool(row.get("injection_flagged")),
            injection_scanned=bool(row.get("injection_scanned", True)),
            meeting=MeetingRef.from_metadata(row.get("meeting")),
        )


# --- RRF -----------------------------------------------------------------------------


def rrf_scores(ranked_lists: Mapping[str, Sequence[UUID]], weights: Mapping[str, float], k: int = 60) -> dict[UUID, float]:
    """score(chunk) = sum over lists of weight / (k + rank), rank starting at 1.

    k=60 (the value from the original RRF paper) flattens the curve: rank 1 vs rank 2 is a
    small difference, so a chunk found by BOTH searches beats one found high by only one.
    """
    scores: dict[UUID, float] = {}
    for name, ids in ranked_lists.items():
        weight = weights.get(name, 1.0)
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight / (k + rank)
    return scores


# --- article boost -------------------------------------------------------------------


def _heading_matches(heading: str, ref: ArticleRef) -> bool:
    """'제12조(경조사휴가)' matches 제12조, but '제120조', '제12조의2' and '제1조' do not."""
    compact = re.sub(r"\s+", "", heading)
    unit = "조" if ref.kind == "article" else "장"
    prefix = f"제{ref.number}{unit}" + (f"의{ref.sub}" if ref.sub else "")
    if not compact.startswith(prefix):
        return False
    rest = compact[len(prefix):]
    if rest[:1].isdigit():
        return False  # 제12 vs 제120
    return ref.sub is not None or not re.match(r"의\d", rest)  # 제12조 must not match 제12조의2


def matches_ref(heading_path: Sequence[str], ref: ArticleRef, addenda: bool) -> bool:
    """True if the chunk sits under exactly this article/chapter.

    부칙 (addenda) restarts numbering at 제1조, so "제1조" alone means the main rules,
    and "부칙 제1조" means the one under 부칙.
    """
    in_addenda = any(re.sub(r"\s+", "", h).startswith("부칙") for h in heading_path)
    if in_addenda != addenda and ref.kind == "article":
        return False
    return any(_heading_matches(h, ref) for h in heading_path)


CHAPTER_BOOST_FACTOR = 0.5  # 제3장 is broader than 제12조, so its chunks get half the boost


def apply_article_boost(candidates: Iterable[Candidate], refs: QueryRefs, boost: float) -> None:
    """Add `boost` to chunks under an article the query names (exact match only)."""
    for c in candidates:
        if any(matches_ref(c.heading_path, r, refs.addenda) for r in refs.articles):
            c.rrf += boost
            c.boosted = True
        elif any(matches_ref(c.heading_path, r, refs.addenda) for r in refs.chapters):
            c.rrf += boost * CHAPTER_BOOST_FACTOR
            c.boosted = True


# --- near-duplicates and diversity ---------------------------------------------------


def _shingles(text: str, n: int = 3) -> set[str]:
    compact = re.sub(r"\s+", "", text)
    return {compact[i : i + n] for i in range(max(1, len(compact) - n + 1))}


def is_near_duplicate(a: Candidate, b: Candidate, threshold: float = 0.8) -> bool:
    """Same document and most of the shorter chunk's text is also in the other one
    (character 3-gram containment). Catches neighbour chunks with big overlaps and repeated
    blocks, but NOT neighbours that only share one overlap sentence: those add new facts."""
    if a.document_id != b.document_id:
        return False
    sa, sb = _shingles(a.content), _shingles(b.content)
    return len(sa & sb) / min(len(sa), len(sb)) >= threshold


def remove_near_duplicates(ranked: Sequence[Candidate]) -> list[Candidate]:
    """Keep the best-ranked chunk of every near-duplicate group (input must be sorted best first)."""
    kept: list[Candidate] = []
    for c in ranked:
        if not any(is_near_duplicate(c, k) for k in kept):
            kept.append(c)
    return kept


def diversify(ranked: Sequence[Candidate], max_per_doc: int, limit: int) -> list[Candidate]:
    """At most `max_per_doc` chunks per document first; the rest only fill remaining places.

    A SOFT cap: with several documents, one long document cannot fill the whole list; with
    a single document, the list is still filled instead of returning only 3 results.
    """
    first: list[Candidate] = []
    overflow: list[Candidate] = []
    per_doc: dict[UUID, int] = {}
    for c in ranked:
        per_doc[c.document_id] = per_doc.get(c.document_id, 0) + 1
        (first if per_doc[c.document_id] <= max_per_doc else overflow).append(c)
    return (first + overflow)[:limit]


def fuse(
    keyword: Sequence[Candidate],
    vector: Sequence[Candidate],
    *,
    refs: QueryRefs,
    weights: Mapping[str, float],
    k: int,
    article_boost: float,
    max_per_doc: int,
    limit: int,
) -> list[Candidate]:
    """Both lists (already sorted best first) -> one ranked, deduplicated, diversified list."""
    merged: dict[UUID, Candidate] = {}
    for c in keyword:
        merged[c.chunk_id] = c
    for c in vector:
        if c.chunk_id in merged:
            merged[c.chunk_id].vector_rank = c.vector_rank
            merged[c.chunk_id].vector_similarity = c.vector_similarity
        else:
            merged[c.chunk_id] = c
    scores = rrf_scores(
        {"keyword": [c.chunk_id for c in keyword], "vector": [c.chunk_id for c in vector]}, weights, k
    )
    for chunk_id, c in merged.items():
        c.rrf = scores.get(chunk_id, 0.0)
    apply_article_boost(merged.values(), refs, article_boost)
    ranked = sorted(merged.values(), key=lambda c: (-c.rrf, c.chunk_index))
    return diversify(remove_near_duplicates(ranked), max_per_doc, limit)
