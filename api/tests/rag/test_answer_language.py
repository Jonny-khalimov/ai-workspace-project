"""Offline (Feature 2): the answer language setting, its prompt rules and its cache key."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from apps.documents.suggestions import english_heading, suggest_questions
from core.rag.cache import cache_scope
from core.rag.prompt import (
    NOT_FOUND_EN,
    NOT_FOUND_KO,
    RULE_4,
    RULE_6,
    SYSTEM_PROMPT,
    build_prompt,
    not_found_message,
    resolve_language,
    system_prompt,
)
from tests.rag.fakes import DOC, FakeSearcher, MemoryCacheBackend, make_service, response, result
from tests.rag.test_prompt import source

pytestmark = pytest.mark.anyio
TEAM = uuid4()
CLAIMS: dict[str, Any] = {"sub": str(uuid4()), "teams": [TEAM]}
FOUND = response([result("제10조(연차휴가)", "제10조(연차휴가) 15일의 유급휴가를 준다.")])


@pytest.mark.parametrize(("preference", "question", "expected"), [
    ("auto", "연차는 며칠이에요?", "ko"),
    ("auto", "How many leave days?", "en"),
    (None, "연차는 며칠이에요?", "ko"),
    ("en", "연차는 며칠이에요?", "en"),  # English mode: Korean question, English answer
    ("ko", "How many leave days?", "ko"),
])
def test_resolve_language(preference: str | None, question: str, expected: str) -> None:
    assert resolve_language(preference, question) == expected


def test_english_mode_prompt_keeps_every_grounding_rule() -> None:
    english = system_prompt("en")
    assert system_prompt(None) == SYSTEM_PROMPT
    assert "English" in english.splitlines()[0]
    # Grounding/citation rules are not removed: only rules 4 (not-found text) and 6 (language) change.
    for line in SYSTEM_PROMPT.splitlines():
        if line.strip() and line not in (RULE_4, RULE_6):
            assert line in english, line
    assert NOT_FOUND_EN in english


def test_built_prompt_carries_the_language() -> None:
    built = build_prompt("연차는 며칠이에요?", [source(1)], [], budget_tokens=8000, max_answer_tokens=500, language="en")
    assert "English" in built.messages[0].content
    assert "English" in built.messages[-1].content  # reminder next to the question


def test_not_found_follows_the_answer_language() -> None:
    assert not_found_message("주차 요금은?", "en") == NOT_FOUND_EN
    assert not_found_message("Parking fee?", "ko") == NOT_FOUND_KO
    assert not_found_message("주차 요금은?") == NOT_FOUND_KO


def test_cache_key_includes_the_answer_language() -> None:
    assert cache_scope([TEAM], None, "en") != cache_scope([TEAM], None, "ko")
    assert cache_scope([TEAM], None, "en").endswith("|lang:en")


async def test_english_and_korean_answers_never_share_a_cache_entry() -> None:
    backend = MemoryCacheBackend()
    backend.docs[DOC] = datetime(2026, 12, 8, tzinfo=UTC)
    service, _, provider = make_service(FOUND, cache_backend=backend, answer="Annual leave is 15 days [1].")
    first = [e async for e in service.answer("연차는 며칠이에요?", CLAIMS, [TEAM], language="en")]
    assert first[-1].data["answer_language"] == "en" and first[-1].data["cache_hit"] is False
    korean = [e async for e in service.answer("연차는 며칠이에요?", CLAIMS, [TEAM], language="ko")]
    assert korean[-1].data["cache_hit"] is False  # same question, other language: a new answer
    again = [e async for e in service.answer("연차는 며칠이에요?", CLAIMS, [TEAM], language="en")]
    assert again[-1].data["cache_hit"] is True
    assert len(provider.calls) == 2  # type: ignore[attr-defined]


async def test_english_mode_not_found_is_english() -> None:
    service, store, _ = make_service(response([], relevant=False))
    events = [e async for e in service.answer("주차 요금은 얼마인가요?", CLAIMS, [TEAM], language="en")]
    assert "".join(e.data["text"] for e in events if e.event == "token") == NOT_FOUND_EN
    assert store.assistant[0].metadata["answer_language"] == "en"


async def test_private_documents_skip_the_cache_and_reach_the_search() -> None:
    backend = MemoryCacheBackend()
    backend.docs[DOC] = datetime(2026, 12, 8, tzinfo=UTC)
    searcher = FakeSearcher(FOUND)
    service, _, _ = make_service(FOUND, cache_backend=backend, searcher=searcher)
    events = [e async for e in service.answer("연차는?", CLAIMS, [TEAM], include_private=True)]
    assert events[-1].data["status"] == "complete"
    assert searcher.options[0] is not None and searcher.options[0].include_private
    assert not backend.rows  # an answer that may quote MY documents is never shared via the cache


def test_suggested_questions_in_english_keep_the_korean_article() -> None:
    assert english_heading("제10조(연차휴가)") == "Article 10 (제10조) (annual paid leave)"
    questions = suggest_questions(["제10조(연차휴가)", "제12조(경조사휴가)"], language="en")
    assert questions[0] == "Tell me about Article 10 (제10조) (annual paid leave)"
    assert all(q.startswith("Tell me about Article") for q in questions)
