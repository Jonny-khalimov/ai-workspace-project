"""Citation numbers inside one agent run.

Every source the run collects gets ONE global number (1, 2, 3, ... across all tool calls),
so the model's final answer can cite [n] from any tool result. A tool that wrote text with
its own local numbers (e.g. a summary citing chunk [7] of a document) calls `register` to
turn them into global numbers and get the matching sources.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from core.rag.citations import process_citations
from core.rag.prompt import PromptSource

_SINGLE = re.compile(r"\[(\d+)\]")


def register(text: str, local_sources: Sequence[PromptSource], offset: int) -> tuple[str, list[PromptSource]]:
    """Keep only valid markers, renumber them by first use, then shift by `offset`.
    Returns the new text and the cited sources with their global numbers."""
    result = process_citations(text, local_sources)
    by_chunk = {s.chunk_id: s for s in local_sources}
    sources = [replace(by_chunk[c.chunk_id], n=c.n + offset) for c in result.citations]
    shifted = _SINGLE.sub(lambda m: f"[{int(m.group(1)) + offset}]", result.text)
    return shifted, sources
