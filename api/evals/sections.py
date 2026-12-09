"""The corpus as SECTIONS: (document title, heading path) -> text, from the default chunking.

Used to validate drafted test items (does the gold article exist? are the key facts written
in it?), to show the judge the reference text, and to list sections for the question writer.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from evals.config import IngestionConfig
from evals.gold import chunk_matches
from evals.ingest import chunk_corpus
from evals.schema import GoldSource


@dataclass(frozen=True)
class Section:
    document: str
    heading_path: tuple[str, ...]
    text: str

    @property
    def label(self) -> str:
        """The gold-label form of this section: the last heading below the title ('' = whole doc)."""
        return self.heading_path[-1] if len(self.heading_path) > 1 else ""


@cache
def corpus_sections() -> tuple[Section, ...]:
    grouped: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    for doc in chunk_corpus(IngestionConfig()):
        for chunk in doc.chunks:
            key = (doc.doc.title, tuple(chunk.heading_path))
            grouped.setdefault(key, []).append(chunk.content[chunk.overlap_chars:] if chunk.overlap_chars else chunk.content)
    return tuple(Section(title, path, "\n".join(texts)) for (title, path), texts in grouped.items())


def sections_for(gold: GoldSource) -> list[Section]:
    return [s for s in corpus_sections() if chunk_matches(s.document, list(s.heading_path), gold)]


def gold_text(golds: Sequence[GoldSource]) -> str:
    parts = []
    for gold in golds:
        found = sections_for(gold)
        # "A|B" alternatives hold the same text: use the first listed document that has it.
        docs = [d for d in gold.documents if any(s.document == d for s in found)][:1]
        for s in (s for s in found if s.document in docs):
            parts.append(f"[{s.document} > {' > '.join(s.heading_path[1:])}]\n{s.text}")
    return "\n\n".join(parts)


def document_titles() -> list[str]:
    return list(dict.fromkeys(s.document for s in corpus_sections()))
