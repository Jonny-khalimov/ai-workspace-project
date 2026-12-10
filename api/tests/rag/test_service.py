"""Offline: the answer service end to end with a fake searcher, store, cache and answer model."""

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

import apps.documents.chat as chat_module
from app.main import app
from apps.documents.agent import get_agent_service
from apps.documents.chat import events_until_disconnect, get_answer_service
from core.ratelimit import MemoryRateLimiter, get_rate_limiter
from core.auth import CurrentUser, get_current_user
from core.db import get_pool
from core.llm.errors import PermanentError
from core.llm.gateway import get_llm_gateway
from core.rag.service import AnswerConfig, AnswerService, ChatEvent, clean_title
from tests.llm.fakes import FakeProvider
from tests.rag.fakes import (
    DOC,
    FakeSearcher,
    MemoryCacheBackend,
    MemoryChatStore,
    StoppableProvider,
    make_service,
    response,
    result,
)

pytestmark = pytest.mark.anyio
TEAM = uuid4()
CLAIMS: dict[str, Any] = {"sub": str(uuid4()), "teams": [TEAM]}

LEAVE = result("제10조(연차휴가)", "제10조(연차휴가) ① 회사는 1년간 80퍼센트 이상 출근한 직원에게 15일의 유급휴가를 준다.")
SICK = result("제11조(병가)", "제11조(병가) 연간 60일의 범위에서 병가를 받을 수 있다.", rerank=5.0)
FOUND = response([LEAVE, SICK])


async def collect(service: AnswerService, question: str = "연차는 며칠이에요?", **kwargs: Any) -> list[ChatEvent]:
    return [e async for e in service.answer(question, CLAIMS, [TEAM], **kwargs)]


def names(events: list[ChatEvent]) -> list[str]:
    """Event names with repeated tokens collapsed: ['meta', ..., 'token', 'citations', 'done']."""
    out: list[str] = []
    for e in events:
        if not (e.event == "token" and out and out[-1] == "token"):
            out.append(e.event)
    return out


def text(events: list[ChatEvent]) -> str:
    return "".join(e.data["text"] for e in events if e.event == "token")


async def test_answer_events_in_order_and_saved() -> None:
    service, store, provider = make_service(FOUND, answer="연차휴가는 15일입니다 [1]. 병가와 다릅니다 [2].")
    events = await collect(service)
    assert names(events) == ["meta", "status", "status", "sources", "token", "citations", "done"]
    assert [e.data["stage"] for e in events if e.event == "status"] == ["searching", "generating"]
    sources = next(e for e in events if e.event == "sources").data
    assert sources["kind"] == "sources" and [s["n"] for s in sources["sources"]] == [1, 2]
    assert "15일" in text(events)
    cites = next(e for e in events if e.event == "citations").data
    assert [c["chunk_id"] for c in cites["citations"]] == [str(LEAVE.chunk_id), str(SICK.chunk_id)]
    done = events[-1].data
    assert done["status"] == "complete" and done["model"] == "answer-model" and done["cache_hit"] is False

    meta = events[0].data
    record = store.assistant[0]
    assert str(record.id) == meta["assistant_message_id"]
    assert record.status == "complete" and record.content == cites["content"]
    assert record.tokens_out and record.latency_ms is not None
    assert record.metadata["standalone_query"] == FOUND.standalone_query
    assert record.metadata["retrieved"][0]["chunk_id"] == str(LEAVE.chunk_id)
    assert {"understand", "generate", "total"} <= record.metadata["timings_ms"].keys()
    assert "trimmed" in record.metadata


async def test_citations_are_renumbered_for_the_frontend() -> None:
    service, _, _ = make_service(FOUND, answer="병가는 60일 [2]. 연차는 15일 [1][9].")
    events = await collect(service)
    cites = next(e for e in events if e.event == "citations").data
    assert cites["content"] == "병가는 60일 [1]. 연차는 15일 [2]."
    assert cites["mapping"] == {"2": 1, "1": 2}
    assert cites["citations"][0]["chunk_id"] == str(SICK.chunk_id)


async def test_not_found_makes_no_answer_llm_call() -> None:
    not_found = response([SICK], relevant=False)
    backend = MemoryCacheBackend()
    service, store, provider = make_service(not_found, cache_backend=backend)
    events = await collect(service, "주차 요금은 얼마인가요?")
    assert provider.calls == []  # type: ignore[attr-defined]
    assert names(events) == ["meta", "status", "sources", "token", "citations", "done"]
    assert text(events) == "제공된 문서에서 찾을 수 없습니다."
    related = next(e for e in events if e.event == "sources").data
    assert related["kind"] == "related" and related["sources"][0]["chunk_id"] == str(SICK.chunk_id)
    assert next(e for e in events if e.event == "citations").data["citations"] == []
    assert events[-1].data["status"] == "not_found"
    assert store.assistant[0].status == "not_found" and store.assistant[0].metadata["related"]
    assert not backend.rows  # "not found" is never cached


async def test_english_question_gets_english_not_found() -> None:
    service, _, _ = make_service(response([], relevant=False))
    events = await collect(service, "What is the parking fee?")
    assert text(events) == "I could not find this in the provided documents."


async def test_second_question_is_a_cache_hit() -> None:
    backend = MemoryCacheBackend()
    backend.docs[DOC] = datetime(2026, 12, 8, tzinfo=UTC)
    store = MemoryChatStore()
    service, _, provider = make_service(FOUND, cache_backend=backend, store=store)
    first = await collect(service)
    assert first[-1].data["cache_hit"] is False and len(backend.rows) == 1

    second = await collect(service)  # a NEW conversation, same question
    assert names(second) == ["meta", "status", "sources", "token", "citations", "done"]
    assert second[-1].data["cache_hit"] is True
    assert text(second) == next(e for e in first if e.event == "citations").data["content"]
    assert provider.calls == ["answer-model"]  # type: ignore[attr-defined]  # only the first answer
    assert store.assistant[1].cache_hit and store.assistant[1].status == "complete"
    assert second[0].data["conversation_id"] != first[0].data["conversation_id"]


async def test_uncited_answers_are_flagged_and_not_cached() -> None:
    backend = MemoryCacheBackend()
    backend.docs[DOC] = datetime(2026, 12, 8, tzinfo=UTC)
    service, store, _ = make_service(FOUND, answer="연차는 15일입니다.", cache_backend=backend)
    events = await collect(service)
    assert next(e for e in events if e.event == "citations").data["uncited"] is True
    assert events[-1].data["uncited"] is True
    assert store.assistant[0].metadata["uncited"] is True
    assert not backend.rows


async def test_llm_error_becomes_a_friendly_error_event() -> None:
    backend = MemoryCacheBackend()
    service, store, _ = make_service(
        FOUND, answer=PermanentError("bad request", provider="fake", model="answer-model", status_code=400),  # type: ignore[arg-type]
        cache_backend=backend,
    )
    events = await collect(service)
    assert events[-1].event == "error"
    assert "다시 시도" in events[-1].data["message"] and events[-1].data["retryable"]
    assert "bad request" not in events[-1].data["message"]  # no internals for the user
    assert store.assistant[0].status == "error"
    assert not backend.rows


async def test_follow_up_sends_history() -> None:
    searcher = FakeSearcher(FOUND)
    service, store, _ = make_service(FOUND, searcher=searcher)
    first = await collect(service)
    conversation_id = first[0].data["conversation_id"]
    from uuid import UUID

    await collect(service, "그럼 3년 일하면요?", conversation_id=UUID(conversation_id))
    question, history = searcher.understood[-1]
    assert question == "그럼 3년 일하면요?"
    assert [m.role for m in history] == ["user", "assistant"]
    assert history[0].content == "연차는 며칠이에요?"


async def test_stop_saves_the_partial_answer_as_stopped() -> None:
    backend = MemoryCacheBackend()
    provider = StoppableProvider(["연차휴가는 ", "15일", "입니다 [1]"])
    service, store, _ = make_service(FOUND, answer=provider, cache_backend=backend)
    seen: list[ChatEvent] = []

    async def consume() -> None:
        async for event in service.answer("연차는 며칠이에요?", CLAIMS, [TEAM]):
            seen.append(event)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(provider.started.wait(), 5)
    task.cancel()  # what the API does when the browser disconnects
    with pytest.raises(asyncio.CancelledError):
        await task

    assert text(seen) == "연차휴가는 15일입니다 [1]"
    assert not any(e.event == "done" for e in seen)
    record = store.assistant[0]
    assert record.status == "stopped"
    assert record.content == "연차휴가는 15일입니다 [1]"
    assert [c.chunk_id for c in record.citations] == [LEAVE.chunk_id]  # partial answers keep their chips
    assert not backend.rows  # stopped answers are never cached


async def test_closing_the_sse_stream_cancels_the_answer() -> None:
    provider = StoppableProvider(["부분 ", "답변"])
    service, store, _ = make_service(FOUND, answer=provider)
    turn = await service.start_turn("연차는 며칠이에요?", CLAIMS, [TEAM])
    stream = events_until_disconnect(service.stream(turn))
    chunks = [await anext(stream) for _ in range(4)]  # meta, status, status, sources
    assert chunks[0].startswith("event: meta\ndata: {")
    await asyncio.wait_for(provider.started.wait(), 5)
    await stream.aclose()  # the response went away
    for _ in range(50):  # the producer task saves on its way out
        if store.assistant:
            break
        await asyncio.sleep(0.01)
    assert store.assistant[0].status == "stopped" and store.assistant[0].content == "부분 답변"


def test_chat_endpoint_streams_sse_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, _ = make_service(FOUND)
    user = CurrentUser(user_id=uuid4(), email="u@example.com", claims=CLAIMS)

    async def teams(pool: object, current: CurrentUser) -> list[Any]:
        return [TEAM]

    async def preference(pool: object, current: CurrentUser) -> str:
        return "auto"

    monkeypatch.setattr(chat_module, "my_team_ids", teams)
    monkeypatch.setattr(chat_module, "answer_language_preference", preference)
    app.dependency_overrides.update({
        get_current_user: lambda: user, get_pool: lambda: None, get_answer_service: lambda: service,
        # Step 10: these questions are routed to Q&A by the rules, so the agent is never used.
        get_agent_service: lambda: None, get_llm_gateway: lambda: service.gateway,
        get_rate_limiter: lambda: MemoryRateLimiter(),  # Step 11: Postgres in the app, memory here
    })
    try:
        client = TestClient(app)  # no lifespan: nothing real is used
        res = client.post("/chat", json={"message": "연차는 며칠이에요?"})
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        events = [block.split("\n")[0].removeprefix("event: ") for block in res.text.strip().split("\n\n")]
        collapsed = [e for i, e in enumerate(events) if not (e == "token" and i and events[i - 1] == "token")]
        assert collapsed == ["meta", "status", "status", "sources", "token", "citations", "done"]

        forbidden = client.post("/chat", json={"message": "연차?", "team_id": str(uuid4())})
        assert forbidden.status_code == 403
        missing = client.post("/chat", json={"message": "연차?", "conversation_id": str(uuid4())})
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.clear()


async def test_document_scope_goes_to_the_searcher() -> None:
    searcher = FakeSearcher(FOUND)
    service, _, _ = make_service(FOUND, searcher=searcher)
    await collect(service, document_ids=[DOC, DOC])
    await collect(service)
    assert searcher.document_scopes == [[DOC], None]


async def test_regenerate_skips_the_cache_replaces_the_entry_and_the_last_turn() -> None:
    backend = MemoryCacheBackend()
    backend.docs[DOC] = datetime(2026, 12, 8, tzinfo=UTC)
    store = MemoryChatStore()
    service, _, provider = make_service(FOUND, cache_backend=backend, store=store)
    first = await collect(service)
    conversation_id = UUID(first[0].data["conversation_id"])
    old_entry = next(iter(backend.rows))

    again = await collect(service, conversation_id=conversation_id, regenerate=True)
    assert again[-1].data["cache_hit"] is False  # answered fresh, although a cached answer exists
    assert provider.calls == ["answer-model", "answer-model"]  # type: ignore[attr-defined]
    assert old_entry not in backend.rows and len(backend.rows) == 1  # the old cached answer is replaced
    roles = [role for role, _ in store.conversations[conversation_id]]
    assert roles == ["user", "assistant"]  # the old question + answer were replaced, not duplicated


async def test_auto_title_after_the_first_answer() -> None:
    provider = FakeProvider("fake", {"answer-model": ["연차휴가는 15일입니다 [1].", '제목: "연차휴가 일수 안내".']})
    service, store, _ = make_service(FOUND, answer=provider)
    service.config = AnswerConfig(auto_title=True)
    events = await collect(service)
    assert events[-1].event == "title" and events[-1].data["title"] == "연차휴가 일수 안내"
    assert store.titles == {UUID(events[0].data["conversation_id"]): "연차휴가 일수 안내"}
    # A follow-up in the same conversation keeps its title: no second title call.
    follow = await collect(service, conversation_id=UUID(events[0].data["conversation_id"]))
    assert all(e.event != "title" for e in follow)


async def test_auto_title_failure_keeps_the_question_as_title() -> None:
    provider = FakeProvider("fake", {"answer-model": ["연차휴가는 15일입니다 [1].", PermanentError("boom", provider="fake", model="answer-model", status_code=400)]})
    service, store, _ = make_service(FOUND, answer=provider)
    service.config = AnswerConfig(auto_title=True)
    events = await collect(service)
    assert events[-1].event == "done" and store.titles == {}


def test_clean_title() -> None:
    assert clean_title('제목: "연차휴가 안내".') == "연차휴가 안내"
    assert clean_title("**출장비 정산 방법**\n설명") == "출장비 정산 방법"
    assert clean_title("가" * 30) == "가" * 19 + "…"
    assert clean_title("   ") == ""
