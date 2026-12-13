"""Korean keyword analysis with Kiwi (shared core).

ONE function, `to_search_terms`, turns text into search terms. It is used for documents
(when chunks are saved -> chunks.content_morphs -> tsv) AND for queries (Step 7), so a
word in a question always becomes exactly the same term as in the document.

Why morphemes: Korean glues particles and endings onto words. "연차휴가는", "연차휴가를",
"연차휴가의" are three different strings, but all contain the noun 연차휴가. Postgres
full-text search splits on spaces only ('simple' config), so we hand it clean content
morphemes separated by spaces:  "연차휴가는 며칠입니까?" -> "연차휴가 연차 휴가 며칠".

Kept:    nouns (NNG, NNP, NNB except filler words), verb/adjective stems (VV, VA),
         roots (XR), foreign words (SL, lowercased), numbers (SN), Hanja (SH).
Dropped: particles (J*), endings (E*), copula (VCP/VCN), prefixes/suffixes (XP*, XS*),
         punctuation and symbols (S* except SL/SN/SH), very common light verbs (하, 되, 있 ...).
"""

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kiwipiepy import Kiwi, Token

USER_DICT_PATH = Path(__file__).with_name("user_dict.txt")

_NOUNS = {"NNG", "NNP", "NNB"}
_KEEP = _NOUNS | {"VV", "VA", "XR", "SL", "SN", "SH"}
# Dependent nouns that only fill grammar ("할 수 있다", "하는 것", "등"): noise in search.
_FILLER_NNB = {"수", "것", "거", "등", "때", "데", "바", "줄", "듯", "뿐", "지", "따위", "중", "시"}
# Light verbs/adjectives found in almost every sentence: they match everything, so they rank nothing.
_LIGHT_STEMS = {"하", "되", "있", "없", "않", "같", "이", "아니"}
# Units that make a number meaningful: "15일", "3개월", "제12조", "80퍼센트".
_UNITS = {
    "일", "년", "개월", "월", "주", "시간", "시", "분", "초", "원", "만원", "천원", "억", "명", "회", "번",
    "개", "세", "차", "년차", "층", "박", "퍼센트", "조", "항", "호", "장", "절", "관", "편",
}
_ARTICLE_UNITS = {"조", "항", "호", "장", "절", "관", "편"}  # 제N조, 제N항, 제N장 ...
_PERCENT = {"%", "％"}


@dataclass(frozen=True)
class KoreanAnalyzer:
    kiwi: Kiwi
    # User-dictionary compounds -> their parts as Kiwi saw them BEFORE the word was
    # added: {"연차휴가": ("연차", "휴가")}. Used to index a compound with its parts.
    compound_parts: dict[str, tuple[str, ...]]
    lock: threading.Lock


def load_analyzer(dict_path: Path = USER_DICT_PATH, *, load_multi_dict: bool = False) -> KoreanAnalyzer:
    """Load Kiwi (~0.7 s) and the user dictionary. Call through `get_analyzer()` (once).

    load_multi_dict=False skips Kiwi's multi-word dictionary: ~150 MB less memory, and the same
    search terms on our documents (tests/retrieval/test_korean.py pins this). Setting:
    KIWI_LOAD_MULTI_DICT."""
    kiwi = Kiwi(load_multi_dict=load_multi_dict)
    entries = _read_user_dict(dict_path)
    parts: dict[str, tuple[str, ...]] = {}
    # 1) Split every word with the base model first: those pieces become the compound's parts.
    #    (All splits BEFORE any add: Kiwi rebuilds its model on the first analysis after an add.)
    for word, _ in entries:
        pieces = tuple(t.form for t in kiwi.tokenize(word) if _base_tag(t.tag) in _NOUNS)
        if len(pieces) > 1:
            parts[word] = pieces
    # 2) Then teach Kiwi the words, so it keeps them whole.
    for word, tag in entries:
        kiwi.add_user_word(word, tag, 0)
    kiwi.tokenize("준비")  # the first analysis after adding words rebuilds the model: do it now, once
    return KoreanAnalyzer(kiwi=kiwi, compound_parts=parts, lock=threading.Lock())


def _read_user_dict(path: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            word, *rest = line.split()
            entries.append((word, rest[0] if rest else "NNP"))
    return entries


_analyzer: KoreanAnalyzer | None = None
_analyzer_lock = threading.Lock()


def get_analyzer() -> KoreanAnalyzer:
    """The one shared analyzer. Kiwi is slow to start, so it is loaded once per process
    (the app warms it up at startup; the lock stops two threads loading it twice)."""
    global _analyzer
    if _analyzer is None:
        with _analyzer_lock:
            if _analyzer is None:
                from app.config import get_settings  # here, not at import: keeps this module light

                _analyzer = load_analyzer(load_multi_dict=get_settings().kiwi_load_multi_dict)
    return _analyzer


def to_search_terms(text: str) -> list[str]:
    """Text -> search terms, in text order, duplicates kept (term frequency matters for ranking).

    - Compound nouns: "연차휴가" -> 연차휴가, 연차, 휴가 (whole word AND parts), so a search
      for any of the three finds it. Works for user-dictionary words and for nouns Kiwi
      splits itself when they are written together ("유급휴가" = 유급+휴가 -> also 유급휴가).
    - Number + unit: "15일" -> 15일, 15. "80%" and "80퍼센트" -> 80퍼센트, 80 (the same term,
      and '%' would be removed by Postgres' parser anyway). "1,000원" -> 1000원, 1000.
    - Articles: "제12조" -> 제12조, 12조, 12, so "제12조" and "12조" both find it.
    """
    analyzer = get_analyzer()
    with analyzer.lock:  # one Kiwi object shared by all threads: analyse one text at a time
        tokens = analyzer.kiwi.tokenize(text)
    return list(_terms(tokens, analyzer.compound_parts))


def to_content_morphs(text: str) -> str:
    """What we store in chunks.content_morphs: the terms joined by spaces."""
    return " ".join(to_search_terms(text))


def unique_terms(terms: Iterable[str]) -> list[str]:
    """Remove duplicates, keep order (for queries: each term once)."""
    return list(dict.fromkeys(terms))


def to_tsquery_text(terms: Sequence[str]) -> str:
    """Terms -> input for Postgres to_tsquery('simple', ...): 'a' | 'b' | 'c' (any term matches;
    ts_rank then puts chunks with more and rarer matches first). Quoting keeps every term a
    plain word, never an operator."""
    return " | ".join("'" + t.replace("'", "''").replace("\\", "") + "'" for t in unique_terms(terms))


# --- internals ---------------------------------------------------------------------


def _base_tag(tag: str) -> str:
    """Kiwi marks irregular stems like 'VV-R' / 'VA-I'; we only need the base tag."""
    return tag.split("-", 1)[0]


def _touching(a: Token, b: Token) -> bool:
    """True if b starts right where a ends (no space between them: same word)."""
    return a.start + a.len == b.start


def _terms(tokens: Sequence[Token], compound_parts: dict[str, tuple[str, ...]]) -> Iterable[str]:
    noun_run: list[str] = []  # nouns written together, e.g. 유급+휴가 in "유급휴가"

    def flush_run() -> Iterable[str]:
        if len(noun_run) > 1:
            yield "".join(noun_run)
        noun_run.clear()

    i = 0
    while i < len(tokens):
        tok, tag = tokens[i], _base_tag(tokens[i].tag)
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None

        # 제 + 12 + 조  ->  제12조, 12조, 12
        if tok.form == "제" and tag == "XPN" and nxt is not None and _base_tag(nxt.tag) == "SN" and _touching(tok, nxt):
            unit = tokens[i + 2] if i + 2 < len(tokens) else None
            if unit is not None and unit.form in _ARTICLE_UNITS and _touching(nxt, unit):
                yield from flush_run()
                number = _number(nxt.form)
                yield from (f"제{number}{unit.form}", f"{number}{unit.form}", number)
                i += 3
                continue

        # 15 + 일 -> 15일, 15 ;  80 + % -> 80퍼센트, 80
        if tag == "SN":
            yield from flush_run()
            number = _number(tok.form)
            if nxt is not None and _touching(tok, nxt) and (nxt.form in _UNITS or nxt.form in _PERCENT):
                unit = "퍼센트" if nxt.form in _PERCENT else nxt.form
                yield from (f"{number}{unit}", number)
                i += 2
                continue
            if number:
                yield number
            i += 1
            continue

        if tag in ("NNG", "NNP") or (tag == "NNB" and tok.form not in _FILLER_NNB):
            if noun_run and not _touching(tokens[i - 1], tok):
                yield from flush_run()
            yield tok.form
            yield from compound_parts.get(tok.form, ())
            if tag != "NNB":
                noun_run.append(tok.form)
            i += 1
            continue

        yield from flush_run()
        if tag in _KEEP and tag not in _NOUNS:
            if tag == "SL":
                yield tok.form.lower()
            elif not (tag in ("VV", "VA") and tok.form in _LIGHT_STEMS):
                yield tok.form
        i += 1
    yield from flush_run()


def _number(form: str) -> str:
    """'1,000' -> '1000' (Postgres would split on the comma)."""
    return form.replace(",", "")
