"""Keep the document's structure through translation (no LLM involved):

  * article headings:  "제10조(연차휴가) ..."  ->  "Article 10 (제10조) (Annual Paid Leave) ..."
    The model is asked for this; `enforce_article_label` makes sure of it afterwards.
  * list markers:      "1.", "-", "①", "가." stay at the start of a list item.
  * Markdown tables:   cells are translated one by one; rows and columns never change
                       (`parse_table` / `render_table`, `fit_shape`).
"""

import re

from core.translation.languages import TargetLanguage

_ARTICLE = re.compile(r"^\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
_MARKER = re.compile(r"^\s*(?:[-*•·]|\d{1,3}[.)]|\(\d{1,3}\)|[①-⑳]|[가-힣][.)])\s*")
_SEPARATOR = re.compile(r"^\|?[\s:|-]*-{3}[\s:|-]*\|?$")


def article_number(source: str) -> str | None:
    """"제10조(...)" -> "10", "제10조의2" -> "10-2", anything else -> None."""
    match = _ARTICLE.match(source)
    if not match:
        return None
    return f"{match.group(1)}-{match.group(2)}" if match.group(2) else match.group(1)


def article_label(source: str, language: TargetLanguage) -> str | None:
    """The label a translated article must start with, e.g. "Article 10 (제10조)"."""
    number = article_number(source)
    if number is None:
        return None
    match = _ARTICLE.match(source)
    assert match is not None
    original = re.sub(r"\s+", "", match.group(0))
    return f"{language.article_label(number)} ({original})"


def enforce_article_label(source: str, translation: str, language: TargetLanguage) -> str:
    """Make a translated article start with its label (fixes "Article 10 ..." without the
    Korean original, or a missing label). Other blocks are returned unchanged."""
    label = article_label(source, language)
    if label is None:
        return translation
    text = translation.strip()
    if text.startswith(label):
        return text
    number = article_number(source) or ""
    english = re.escape(language.article_label(number))
    leading = re.compile(rf"^{english}\b\s*(?:\(\s*제\s*[\d\s]+조(?:\s*의\s*\d+)?\s*\))?\s*[:.]?\s*")
    rest = leading.sub("", text, count=1)
    return f"{label} {rest}".strip()


def list_marker(text: str) -> str:
    match = _MARKER.match(text)
    return match.group(0).strip() if match else ""


def keep_list_marker(source: str, translation: str) -> str:
    """"1. 회사의 ..." translated as "Follow the ..." -> "1. Follow the ..."."""
    marker = list_marker(source)
    text = translation.strip()
    if not marker or text.startswith(marker):
        return text
    return f"{marker} {_MARKER.sub('', text, count=1) if list_marker(text) else text}"


# ---- Markdown tables -------------------------------------------------------------------------


def parse_table(markdown: str) -> list[list[str]]:
    """Rows of cells; the header separator line (| --- |) is dropped. Escaped "\\|" stays in a cell."""
    rows: list[list[str]] = []
    for line in markdown.splitlines():
        line = line.strip()
        if not line.startswith("|") or _SEPARATOR.match(line):
            continue
        inner = line[1:-1] if line.endswith("|") and not line.endswith("\\|") else line[1:]
        rows.append([cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", inner)])
    return rows


def render_table(rows: list[list[str]]) -> str:
    """The same Markdown shape as the parsers write: header row, separator, body rows."""
    if not rows:
        return ""

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(" ".join(c.split()).replace("|", "\\|") for c in cells) + " |"

    width = max(len(r) for r in rows)
    lines = [line(rows[0]), "| " + " | ".join(["---"] * width) + " |"]
    lines += [line(r) for r in rows[1:]]
    return "\n".join(lines)


def same_shape(source: list[list[str]], translated: list[list[str]]) -> bool:
    return len(source) == len(translated) and all(len(a) == len(b) for a, b in zip(source, translated, strict=True))


def fit_shape(source: list[list[str]], translated: list[list[str]]) -> list[list[str]]:
    """Force the source's shape: missing cells keep the ORIGINAL text, extra cells are dropped.
    Used only when the model got the shape wrong twice (the block is then flagged for review)."""
    fitted: list[list[str]] = []
    for i, row in enumerate(source):
        new = translated[i] if i < len(translated) else []
        fitted.append([new[j] if j < len(new) else cell for j, cell in enumerate(row)])
    return fitted
