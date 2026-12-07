"""Structure-first chunking: ParsedDocument -> list[Chunk].

Pipeline:
  1. SECTIONS   Walk the blocks. Every heading, every 장/절/부칙 line and every
                제N조 starts a new section with its heading path. Headings themselves
                never become content.
  2. UNITS      Inside a section, paragraphs are split into sentences (Kiwi), list
                items stay whole, tables stay whole. A unit is never cut.
  3. PACKING    Units are packed into chunks of ~target chars (never above max).
                Tables become their own chunks, split by rows if too big, each part
                repeating the header row and the table's caption.
  4. MERGE      Text chunks below min chars join a neighbour IN THE SAME SECTION.
  5. OVERLAP    The last N sentences of a text chunk are repeated at the start of the
                next text chunk in the same section.
  6. (optional) MERGE ARTICLES  With merge_small_articles, tiny neighbouring 제N조 of
                the same chapter are combined (off by default: one article per chunk).

Every heading path starts with the document title, so no chunk is ever "without context".

Deterministic: no randomness, no time, the same input always gives the same chunks.
"""

from dataclasses import dataclass, field
from typing import Literal

from core.ingestion.chunking.legal import article_marker, heading_marker, structure_marker
from core.ingestion.chunking.models import Chunk, ChunkSettings, ChunkType
from core.ingestion.chunking.sentences import split_sentences
from core.ingestion.models import Block, ParsedDocument
from core.tokens import estimate_tokens

CONTEXT_MAX_CHARS = 150  # the sentence before a table becomes its context, capped at this length

type UnitKind = Literal["sentence", "item", "table"]


@dataclass
class _Unit:
    kind: UnitKind
    text: str
    order: int  # the source block's order
    page: int | None
    starts_block: bool  # first sentence of its paragraph -> joined with a newline, not a space


@dataclass
class _Section:
    path: list[str]
    units: list[_Unit] = field(default_factory=list)
    captions: dict[int, _Unit] = field(default_factory=dict)  # table unit index -> caption unit


@dataclass
class _Draft:
    kind: ChunkType
    units: list[_Unit]
    content: str = ""  # tables only (built while splitting rows)
    context: str | None = None  # tables only: caption, kept out of the content
    overlap: list[_Unit] = field(default_factory=list)


def chunk_document(document: ParsedDocument, settings: ChunkSettings | None = None) -> list[Chunk]:
    settings = settings or ChunkSettings()
    chunks: list[Chunk] = []
    for section in _sections(document.blocks, settings, document.title):
        drafts = _pack(section, settings)
        drafts = _merge_small(drafts, settings)
        _add_overlap(drafts, settings)
        chunks.extend(_to_chunk(draft, section.path) for draft in drafts)
    if settings.merge_small_articles:
        chunks = _merge_small_articles(chunks, settings)
    for index, chunk in enumerate(chunks):
        chunk.chunk_index = index
    return chunks


# --- 1 + 2. sections and units -------------------------------------------------------


def _sections(blocks: list[Block], settings: ChunkSettings, title: str) -> list[_Section]:
    root = " ".join(title.split()) or "Untitled"
    # Open headings: (level, title). The document title is the root at level -1, so it is
    # never closed and every heading path starts with it.
    stack: list[tuple[int, str]] = [(-1, root)]
    sections: list[_Section] = []
    current = _Section(path=[root])

    def open_section(level: int, title: str) -> None:
        nonlocal current
        while stack and stack[-1][0] >= level:  # close same-or-deeper levels
            stack.pop()
        stack.append((level, title))
        if current.units:
            sections.append(current)
        current = _Section(path=[t for _, t in stack])

    for block in blocks:
        if block.type == "heading":
            if " ".join(block.text.split()) == stack[-1][1]:
                continue  # same text as the heading just above (the root title, or a repeated title)
            legal = heading_marker(block.text)
            level = legal.level if legal else int(block.metadata.get("level", 1))
            open_section(level, block.text)
            continue

        if block.type == "table":
            previous = current.units[-1] if current.units else None
            if previous and previous.kind != "table" and previous.order == block.order - 1:
                current.captions[len(current.units)] = previous
            current.units.append(_Unit("table", block.text, block.order, block.page_number, True))
            continue

        # A short line that is only "제3장 휴가" / "부칙" is a heading the parser missed.
        structure = structure_marker(block.text)
        if structure:
            open_section(structure.level, structure.label)
            continue

        if block.type == "list" and len(block.text) <= settings.max_chars:
            pieces, kind = [block.text], "item"  # a list item is never split
        else:
            pieces, kind = split_sentences(block.text), "sentence"
        for i, piece in enumerate(pieces):
            article = article_marker(piece)  # "제12조(연차휴가) ①…" opens an article section
            if article:
                open_section(article.level, article.label)
            current.units.append(_Unit(kind, piece, block.order, block.page_number, i == 0 or article is not None))  # type: ignore[arg-type]

    if current.units:
        sections.append(current)
    return sections


# --- 3. packing ----------------------------------------------------------------------


def _join(units: list[_Unit]) -> str:
    out = ""
    for i, unit in enumerate(units):
        if i > 0:
            out += "\n" if unit.starts_block or unit.kind == "item" else " "
        out += unit.text
    return out


def _pack(section: _Section, settings: ChunkSettings) -> list[_Draft]:
    drafts: list[_Draft] = []
    pending: list[_Unit] = []

    def flush() -> None:
        nonlocal pending
        if pending:
            drafts.append(_Draft("text", pending))
            pending = []

    units = section.units
    for index, unit in enumerate(units):
        if unit.kind == "table":
            flush()
            drafts.extend(_table_drafts(unit, section.captions.get(index), settings))
            continue

        # Rule 3: a list that fits in a fresh chunk but not in the current one starts a new chunk.
        if unit.kind == "item" and (index == 0 or units[index - 1].kind != "item") and pending:
            run = [unit]
            for following in units[index + 1 :]:
                if following.kind != "item":
                    break
                run.append(following)
            if len(_join(pending + run)) > settings.max_chars and len(_join(run)) <= settings.max_chars:
                flush()

        if pending:
            current = len(_join(pending))
            combined = len(_join([*pending, unit]))
            if combined > settings.max_chars or (combined > settings.target_chars and current >= settings.min_chars):
                flush()
        pending.append(unit)  # a single unit longer than max still goes in whole (never cut)
    flush()
    return drafts


def _caption(unit: _Unit | None) -> str | None:
    """The sentence before a table, capped at CONTEXT_MAX_CHARS (cut at a space, with '…')."""
    if unit is None:
        return None
    text = unit.text
    if len(text) <= CONTEXT_MAX_CHARS:
        return text
    cut = text[: CONTEXT_MAX_CHARS - 1]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return f"{cut}…"


def _table_drafts(table: _Unit, caption: _Unit | None, settings: ChunkSettings) -> list[_Draft]:
    """Whole table if it fits; otherwise split BETWEEN rows, each part repeating the header.

    The caption is stored as `context` on every part (not inside the content); its length
    still counts against max_chars, because Step 6 embeds context + content together.
    """
    context = _caption(caption)
    reserve = len(context) + 1 if context else 0
    sources = [caption, table] if caption else [table]
    if reserve + len(table.text) <= settings.max_chars:
        return [_Draft("table", sources, content=table.text, context=context)]

    lines = table.text.split("\n")
    header, rows = lines[:2], lines[2:]  # Markdown: header row + "| --- |" separator
    parts: list[list[str]] = [[]]
    for row in rows:
        candidate = "\n".join([*header, *parts[-1], row])
        if parts[-1] and reserve + len(candidate) > settings.max_chars:
            parts.append([])  # a single row longer than max still goes in whole
        parts[-1].append(row)
    return [_Draft("table", sources, content="\n".join([*header, *part]), context=context) for part in parts]


# --- 4. merge tiny chunks ----------------------------------------------------------


def _merge_small(drafts: list[_Draft], settings: ChunkSettings) -> list[_Draft]:
    """Merge text drafts under min with an adjacent TEXT draft (same section), if it fits."""
    merged = list(drafts)
    changed = True
    while changed:
        changed = False
        for i, draft in enumerate(merged):
            if draft.kind != "text" or len(_join(draft.units)) >= settings.min_chars:
                continue
            for j in (i - 1, i + 1):  # prefer the previous chunk, then the next one
                if 0 <= j < len(merged) and merged[j].kind == "text":
                    first, second = (merged[j], draft) if j < i else (draft, merged[j])
                    if len(_join(first.units + second.units)) <= settings.max_chars:
                        merged[min(i, j)] = _Draft("text", first.units + second.units)
                        del merged[max(i, j)]
                        changed = True
                        break
            if changed:
                break
    return merged


# --- 5. overlap --------------------------------------------------------------------


def _add_overlap(drafts: list[_Draft], settings: ChunkSettings) -> None:
    n = settings.overlap_sentences
    if n <= 0:
        return
    for previous, draft in zip(drafts, drafts[1:], strict=False):
        if previous.kind != "text" or draft.kind != "text":
            continue  # no overlap into or out of tables
        overlap = previous.units[-n:]
        if len(_join(overlap + draft.units)) <= settings.max_chars:  # skip if it would exceed max
            draft.overlap = overlap


# --- output ----------------------------------------------------------------------


def _to_chunk(draft: _Draft, path: list[str]) -> Chunk:
    if draft.kind == "table":
        content, overlap_chars = draft.content, 0
    else:
        body = _join(draft.units)
        if draft.overlap:
            overlap_text = _join(draft.overlap)
            content, overlap_chars = f"{overlap_text}\n{body}", len(overlap_text) + 1
        else:
            content, overlap_chars = body, 0
    pages = [u.page for u in draft.units if u.page is not None]
    return Chunk(
        content=content,
        chunk_type=draft.kind,
        heading_path=list(path),
        page_start=min(pages) if pages else None,
        page_end=max(pages) if pages else None,
        char_count=len(content),
        token_estimate=estimate_tokens(content),
        block_orders=sorted({u.order for u in draft.units}),
        overlap_chars=overlap_chars,
        context=draft.context,
    )


# --- 6. optional: merge tiny articles ---------------------------------------------------


def _starts_article(chunk: Chunk) -> bool:
    return chunk.chunk_type == "text" and article_marker(chunk.content[chunk.overlap_chars :]) is not None


def _merge_small_articles(chunks: list[Chunk], settings: ChunkSettings) -> list[Chunk]:
    """Combine a tiny 제N조 chunk with the neighbouring article chunk of the SAME chapter.

    Only when merge_small_articles=True. Never merges tables, never crosses a chapter
    (the parent heading path must match), and stays within target_chars. The merged
    chunk's last path element names the range: "제1조(목적) ~ 제3조(정의)".
    """
    merged: list[Chunk] = []
    for chunk in chunks:
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and previous.chunk_type == "text"
            and article_marker(previous.heading_path[-1]) is not None
            and _starts_article(chunk)
            and previous.heading_path[:-1] == chunk.heading_path[:-1]
            and (previous.char_count < settings.min_chars or chunk.char_count < settings.min_chars)
            and previous.char_count + 1 + chunk.char_count <= settings.target_chars
        ):
            first_label = previous.heading_path[-1].split(" ~ ")[0]
            content = f"{previous.content}\n{chunk.content}"
            pages = [p for p in (previous.page_start, previous.page_end, chunk.page_start, chunk.page_end) if p is not None]
            merged[-1] = previous.model_copy(
                update={
                    "content": content,
                    "heading_path": [*chunk.heading_path[:-1], f"{first_label} ~ {chunk.heading_path[-1]}"],
                    "page_start": min(pages) if pages else None,
                    "page_end": max(pages) if pages else None,
                    "char_count": len(content),
                    "token_estimate": estimate_tokens(content),
                    "block_orders": sorted({*previous.block_orders, *chunk.block_orders}),
                }
            )
        else:
            merged.append(chunk)
    return merged
