"""Text cleanup shared by all parsers."""

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence

_SPACES = re.compile(r"[ \t 　​]+")  # incl. no-break and full-width spaces
_BLANK_LINES = re.compile(r"\n{3,}")
_PAGE_NUMBER = re.compile(
    r"^\s*(?:[-–—]\s*\d{1,4}\s*[-–—]|\d{1,4}\s*/\s*\d{1,4}|page\s*\d{1,4}|\d{1,4}\s*쪽|\d{1,4})\s*$",
    re.IGNORECASE,
)


def clean_text(text: str) -> str:
    """NFC, collapse spaces, trim lines. Korean punctuation (「」·…) is left untouched."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def clean_inline(text: str) -> str:
    """Like clean_text, but one line (for table cells and headings)."""
    return _SPACES.sub(" ", unicodedata.normalize("NFC", text).replace("\n", " ")).strip()


def is_page_number(line: str) -> bool:
    """'3', '- 3 -', '3 / 10', 'Page 3', '3쪽'."""
    return bool(_PAGE_NUMBER.match(line))


def repeated_lines(pages: Sequence[Sequence[str]], min_ratio: float = 0.5) -> set[str]:
    """Lines at the top/bottom of pages that repeat on many pages (headers/footers).

    Digits are ignored when comparing, so "보고서 - 3 -" and "보고서 - 4 -" match.
    Only the first and last 2 lines of each page are considered.
    """
    if len(pages) < 2:
        return set()
    counts: Counter[str] = Counter()
    for lines in pages:
        edges = {_digits_free(line) for line in [*lines[:2], *lines[-2:]] if line.strip()}
        counts.update(edges)
    threshold = max(2, int(len(pages) * min_ratio + 0.999))
    return {key for key, n in counts.items() if n >= threshold and key}


def is_repeated(line: str, repeated: set[str]) -> bool:
    return _digits_free(line) in repeated


def _digits_free(line: str) -> str:
    return re.sub(r"\d+", "#", clean_inline(line))


def markdown_table(rows: Sequence[Sequence[str | None]]) -> str:
    """Rows of cells -> a Markdown table. The first row is the header.

    Empty rows and empty columns are dropped; pipes are escaped; newlines in a cell
    become spaces (Markdown table cells are one line).
    """
    cells = [[clean_inline(c or "").replace("|", "\\|") for c in row] for row in rows]
    cells = [row for row in cells if any(row)]
    if not cells:
        return ""
    width = max(len(row) for row in cells)
    cells = [row + [""] * (width - len(row)) for row in cells]
    keep = [i for i in range(width) if any(row[i] for row in cells)]
    cells = [[row[i] for i in keep] for row in cells]
    if not keep:
        return ""
    header, body = cells[0], cells[1:]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(lines)


_BULLET = re.compile(r"^\s*(?:[□■○●◦•▪▫◆◇※∙·\-–*]|o(?=\s)|\(?\d{1,2}\)|[가-하]\.|[①-⑳])\s*")
_HEADING = re.compile(
    r"^(?:제\s*\d+\s*[장절편부]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*[.\s]|\d{1,2}\s*[.)]?\s+\S|[IVX]+\.\s)"
)


def looks_like_list_item(line: str) -> bool:
    return bool(_BULLET.match(line))


def looks_like_heading(line: str) -> bool:
    """Numbered titles like '01 서론', 'Ⅰ. 개요', '제1장 총칙' (short, not a sentence)."""
    stripped = line.strip()
    return (
        0 < len(stripped) <= 40
        and bool(_HEADING.match(stripped))
        and not stripped.endswith(("다.", "요.", "니다", "."))
    )
