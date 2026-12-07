"""Stage 1 of search: understand the query (shared core).

- normalize (NFC) and find article references (제N조, 제N장, 부칙),
- rewrite with the LLM gateway: a follow-up question becomes standalone, and a few related
  Korean terms are added (출장비 -> 출장, 경비, 비용),
- turn everything into SAFE keyword terms for the tsquery.

Rewriting is optional: if it is skipped, fails or times out, the original query is used.
"""

import asyncio
import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, Field

from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage
from core.retrieval.cache import LRUCache
from core.retrieval.korean import to_search_terms, unique_terms

logger = logging.getLogger(__name__)

MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 500  # per message
MAX_EXTRA_TERMS = 8  # keywords / expanded terms we accept from the model


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


# --- normalize + article references ------------------------------------------------

# Only with "제": "12조원" (money) or "12시" (time) are not article references.
_ARTICLE = re.compile(r"제\s*(\d{1,4})\s*조(?:\s*의\s*(\d{1,3}))?")
_CHAPTER = re.compile(r"제\s*(\d{1,3})\s*장")
_ADDENDA = re.compile(r"부\s*칙")


@dataclass(frozen=True)
class ArticleRef:
    """A reference the query makes: 제12조 / 제12조의2 / 제3장, maybe inside 부칙."""

    kind: Literal["article", "chapter"]
    number: int
    sub: int | None = None  # 제12조의2 -> 2

    @property
    def label(self) -> str:
        unit = "조" if self.kind == "article" else "장"
        return f"제{self.number}{unit}" + (f"의{self.sub}" if self.sub else "")


@dataclass(frozen=True)
class QueryRefs:
    refs: tuple[ArticleRef, ...]
    addenda: bool  # the query mentions 부칙

    @property
    def articles(self) -> list[ArticleRef]:
        return [r for r in self.refs if r.kind == "article"]

    @property
    def chapters(self) -> list[ArticleRef]:
        return [r for r in self.refs if r.kind == "chapter"]


def normalize_query(text: str) -> str:
    """NFC (macOS/iOS may send decomposed Hangul) and collapse whitespace."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def find_refs(text: str) -> QueryRefs:
    refs: list[ArticleRef] = [
        ArticleRef("article", int(m.group(1)), int(m.group(2)) if m.group(2) else None)
        for m in _ARTICLE.finditer(text)
    ]
    refs += [ArticleRef("chapter", int(m.group(1))) for m in _CHAPTER.finditer(text)]
    return QueryRefs(refs=tuple(dict.fromkeys(refs)), addenda=bool(_ADDENDA.search(text)))


# --- rewriting -----------------------------------------------------------------------


class QueryRewrite(BaseModel):
    """What the model must return (validated JSON)."""

    standalone_query: str = Field(min_length=1, max_length=300)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    expanded_terms: list[str] = Field(default_factory=list, max_length=12)


type RewriteStatus = Literal["rewritten", "cached", "skipped_specific", "disabled", "failed"]


@dataclass(frozen=True)
class RewriteOutcome:
    standalone_query: str
    keywords: list[str]
    expanded_terms: list[str]
    status: RewriteStatus
    model: str | None = None
    error: str | None = None


REWRITE_SYSTEM = """You rewrite search queries for a Korean company-document search engine.
Return JSON with:
- standalone_query: the user's question as ONE self-contained Korean question. If there is chat
  history and the question is a follow-up (e.g. "그럼 신입은요?"), fill in what it refers to from
  the history. Do not answer the question. Keep article numbers (제N조) exactly as written.
- keywords: 2-5 important Korean nouns from the standalone question.
- expanded_terms: 0-5 closely related Korean terms that documents might use instead: parts of
  compound words and common synonyms (e.g. 출장비 -> 출장, 경비, 비용; 연차 -> 연차휴가, 유급휴가).
  Only terms with the same meaning or a direct part of it, never loosely related topics."""


def should_rewrite(query: str, refs: QueryRefs, history: Sequence[HistoryMessage], specific_chars: int) -> bool:
    """Skip the LLM call when it cannot help much: no history AND the query is already specific
    (it names an article, or it is long enough to carry its own context)."""
    if history:
        return True
    return not (refs.articles or len(query) >= specific_chars)


def _rewrite_messages(query: str, history: Sequence[HistoryMessage]) -> list[ChatMessage]:
    lines = [f"{m.role}: {m.content[:MAX_HISTORY_CHARS]}" for m in history[-MAX_HISTORY_MESSAGES:]]
    user = (f"Chat history:\n{chr(10).join(lines)}\n\n" if lines else "") + f"Question: {query}"
    return [ChatMessage(role="system", content=REWRITE_SYSTEM), ChatMessage(role="user", content=user)]


def _clean_terms(terms: Iterable[str]) -> list[str]:
    cleaned = [normalize_query(t)[:30] for t in terms]
    return unique_terms(t for t in cleaned if t)[:MAX_EXTRA_TERMS]


type RewriteKey = tuple[str, tuple[tuple[str, str], ...]]


async def rewrite_query(
    query: str,
    history: Sequence[HistoryMessage],
    gateway: LLMGateway,
    cache: LRUCache[RewriteKey, RewriteOutcome],
    *,
    timeout_s: float,
) -> RewriteOutcome:
    """Call the gateway (task "fast"). Never raises: on any failure, the original query is used."""
    key: RewriteKey = (query, tuple((m.role, m.content[:MAX_HISTORY_CHARS]) for m in history[-MAX_HISTORY_MESSAGES:]))
    cached = cache.get(key)
    if cached is not None:
        return replace(cached, status="cached")
    try:
        async with asyncio.timeout(timeout_s):
            result = await gateway.generate_json(
                _rewrite_messages(query, history), QueryRewrite, task="fast", temperature=0.0, max_tokens=400
            )
    except (LLMError, TimeoutError) as err:
        error = f"{type(err).__name__}: {str(err)[:200]}" if str(err) else type(err).__name__
        logger.warning("search_rewrite_failed using the original query (%s)", error)
        return RewriteOutcome(query, [], [], status="failed", error=error)
    data = result.data
    outcome = RewriteOutcome(
        standalone_query=normalize_query(data.standalone_query) or query,
        keywords=_clean_terms(data.keywords),
        expanded_terms=_clean_terms(data.expanded_terms),
        status="rewritten",
        model=result.response.model,
    )
    cache.put(key, outcome)
    return outcome


# --- safe keyword terms --------------------------------------------------------------

# Anything that is not a letter or digit: quotes, & | ! : ( ) * < > \ and so on. Postgres'
# 'simple' parser would split on these anyway, and inside to_tsquery they are OPERATORS,
# so they are removed before a term gets anywhere near SQL.
_NOT_WORD = re.compile(r"[\W_]+", re.UNICODE)


def safe_term(term: str) -> str:
    """'c++' -> 'c', "o'neil" -> 'oneil', '제12조' -> '제12조'. Lowercased like the index."""
    return _NOT_WORD.sub("", term).lower()


def keyword_terms(texts: Iterable[str]) -> list[str]:
    """Kiwi terms of all texts (standalone query + keywords + expanded terms), made safe,
    each once. The SQL ORs them: any term may match, more and rarer matches rank higher."""
    terms: list[str] = []
    for text in texts:
        terms += (safe_term(t) for t in to_search_terms(text))
    return unique_terms(t for t in terms if t)
