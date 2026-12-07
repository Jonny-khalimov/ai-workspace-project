"""Step 8 chat + answer cache against the local Supabase stack (real RLS, real tables).

The searcher and the answer model are fakes (no LLM quota); conversations, messages and the
answer cache are the real Postgres implementations, always used AS THE USER.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from apps.documents.chat import get_answer_service
from core.db import DbPool, create_pool, get_pool
from core.rag.cache import PgCacheBackend, SemanticCache
from core.rag.citations import Citation
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import PgChatStore
from core.retrieval.search import SearchResult, SearchScores
from tests.conftest import SignedUpUser
from tests.rag.fakes import FakeSearcher, answer_gateway, response, unit_vector
from tests.retrieval.fakes import fake_vector
from tests.test_documents_integration import SignUp, auth, team_of
from tests.test_search_integration import add_chunk, add_document, org_of

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
DIM = 768


class World:
    """The fake searcher's results point at REAL chunks of a real document."""

    def __init__(self) -> None:
        self.searcher = FakeSearcher(response([]), vector=fake_vector("연차휴가는 며칠인가요?", DIM))

    def use(self, document_id: UUID, chunk_id: UUID) -> None:
        self.searcher.response = response([SearchResult(
            chunk_id=chunk_id, document_id=document_id, document_title="취업규칙",
            heading_path=["취업규칙", "제10조(연차휴가)"], page_start=None, page_end=None, chunk_type="text",
            chunk_index=0, content="제10조(연차휴가) 15일의 유급휴가를 준다.", matched_terms=[],
            scores=SearchScores(rerank=9.0),
        )])


@pytest.fixture
def world() -> Iterator[World]:
    w = World()
    gateway, _ = answer_gateway("연차휴가는 15일입니다 [1].")

    def service(pool: DbPool = Depends(get_pool)) -> AnswerService:
        cache = SemanticCache(PgCacheBackend(pool))
        return AnswerService(gateway, w.searcher, PgChatStore(pool), cache, AnswerConfig())

    app.dependency_overrides[get_answer_service] = service
    try:
        yield w
    finally:
        app.dependency_overrides.pop(get_answer_service, None)


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def chat(client: TestClient, user: SignedUpUser, message: str = "연차는 며칠이에요?", **body: Any) -> list[tuple[str, Any]]:
    res = client.post("/chat", json={"message": message, **body}, headers=auth(user))
    assert res.status_code == 200, res.text
    events = []
    for block in res.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def last(events: list[tuple[str, Any]], name: str) -> Any:
    return [data for event, data in events if event == name][-1]


def as_user(admin_db: psycopg.Connection[DictRow], user: SignedUpUser, sql: str, params: tuple[Any, ...]) -> list[DictRow]:
    """Run one query AS the user (RLS on), the way the API does."""
    with admin_db.transaction():
        admin_db.execute("set local role authenticated")
        admin_db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(user.claims),))
        rows = admin_db.execute(sql, params).fetchall()
        admin_db.execute("reset role")
    return rows


def real_chunk(admin_db: psycopg.Connection[DictRow], team_id: UUID) -> tuple[UUID, UUID]:
    doc = add_document(admin_db, team_id, "취업규칙")
    chunk = add_chunk(admin_db, doc, 0, "제10조(연차휴가) 15일의 유급휴가를 준다.", fake_vector("c", DIM), "제10조(연차휴가)")
    return doc, chunk


def test_conversations_are_private(
    client: TestClient, world: World, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    owner, other = sign_up("Owner Corp"), sign_up("Other Corp")
    world.use(*real_chunk(admin_db, team_of(admin_db, owner)))

    events = chat(client, owner)
    meta, done = events[0][1], last(events, "done")
    assert done["status"] == "complete"
    conversation_id, answer_id = meta["conversation_id"], meta["assistant_message_id"]

    follow_up = chat(client, owner, "그럼 3년 일하면요?", conversation_id=conversation_id)
    assert follow_up[0][1]["conversation_id"] == conversation_id
    assert world.searcher.understood[-1][1][0].content == "연차는 며칠이에요?"  # history from the DB

    mine = client.get("/conversations", headers=auth(owner)).json()
    assert [c["id"] for c in mine] == [conversation_id] and mine[0]["title"] == "연차는 며칠이에요?"
    messages = client.get(f"/conversations/{conversation_id}/messages", headers=auth(owner)).json()
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[1]["citations"][0]["heading_path"][-1] == "제10조(연차휴가)"

    # The other user: nothing via the API ...
    assert client.get("/conversations", headers=auth(other)).json() == []
    assert client.get(f"/conversations/{conversation_id}/messages", headers=auth(other)).status_code == 404
    assert client.delete(f"/conversations/{conversation_id}", headers=auth(other)).status_code == 404
    assert client.patch(f"/messages/{answer_id}/feedback", json={"value": -1}, headers=auth(other)).status_code == 404
    assert chat_status(client, other, conversation_id) == 404  # cannot post into it either
    # ... and nothing directly in the database with RLS on.
    assert as_user(admin_db, other, "select id from public.messages where conversation_id = %s", (conversation_id,)) == []
    assert as_user(admin_db, other, "select id from public.conversations where id = %s", (conversation_id,)) == []

    assert client.delete(f"/conversations/{conversation_id}", headers=auth(owner)).status_code == 204
    assert client.get("/conversations", headers=auth(owner)).json() == []


def chat_status(client: TestClient, user: SignedUpUser, conversation_id: str) -> int:
    return client.post("/chat", json={"message": "x", "conversation_id": conversation_id}, headers=auth(user)).status_code


def test_feedback_is_saved(
    client: TestClient, world: World, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Feedback Corp")
    world.use(*real_chunk(admin_db, team_of(admin_db, user)))
    meta = chat(client, user)[0][1]
    answer_id = meta["assistant_message_id"]

    res = client.patch(f"/messages/{answer_id}/feedback", json={"value": -1, "comment": "조항이 틀림"}, headers=auth(user))
    assert res.status_code == 204
    row = admin_db.execute("select feedback, feedback_comment from public.messages where id = %s", (answer_id,)).fetchone()
    assert row == {"feedback": -1, "feedback_comment": "조항이 틀림"}
    # Only assistant messages take feedback.
    question_id = meta["user_message_id"]
    assert client.patch(f"/messages/{question_id}/feedback", json={"value": 1}, headers=auth(user)).status_code == 404
    assert client.patch(f"/messages/{answer_id}/feedback", json={"value": 5}, headers=auth(user)).status_code == 422


def test_cache_hit_then_document_delete_invalidates(
    client: TestClient, world: World, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Cache Corp")
    team_id = team_of(admin_db, user)
    doc, chunk = real_chunk(admin_db, team_id)
    world.use(doc, chunk)

    assert last(chat(client, user), "done")["cache_hit"] is False
    rows = admin_db.execute("select team_ids, cited_document_ids, hit_count from public.answer_cache "
                            "where org_id = %s", (org_of(admin_db, team_id),)).fetchall()
    assert rows == [{"team_ids": [team_id], "cited_document_ids": [doc], "hit_count": 0}]

    second = chat(client, user)  # new conversation, same question
    assert last(second, "done")["cache_hit"] is True
    assert "15일" in last(second, "citations")["content"]

    # Reprocessing a document moves its updated_at: the entry is stale.
    admin_db.execute("update public.documents set updated_at = now() + interval '1 second' where id = %s", (doc,))
    assert last(chat(client, user), "done")["cache_hit"] is False  # answered fresh, re-cached
    assert last(chat(client, user), "done")["cache_hit"] is True

    client.delete(f"/documents/{doc}", headers=auth(user))
    admin_db.execute("delete from public.documents where id = %s", (doc,))  # in case the API needs Storage
    assert last(chat(client, user), "done")["cache_hit"] is False
    left = admin_db.execute("select count(*) as n from public.answer_cache where %s = any(cited_document_ids)", (doc,)).fetchone()
    assert left == {"n": 0}  # the stale entry was deleted; the new answer cites a deleted doc, so it is not cached


async def test_cache_never_crosses_teams(sign_up: SignUp, admin_db: psycopg.Connection[DictRow]) -> None:
    owner, colleague, outsider = sign_up("Team Corp"), sign_up("Team Corp 2"), sign_up("Outsider Corp")
    general = team_of(admin_db, owner)
    org = org_of(admin_db, general)
    sales = admin_db.execute("insert into public.teams (org_id, name) values (%s, 'Sales') returning id", (org,)).fetchone()
    assert sales is not None
    sales_id = sales["id"]
    # colleague moves into owner's company, member of General ONLY.
    colleague_old_org = org_of(admin_db, team_of(admin_db, colleague))
    admin_db.execute("update public.profiles set org_id = %s where id = %s", (org, colleague.user_id))
    admin_db.execute("delete from public.team_members where user_id = %s", (colleague.user_id,))
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s), (%s, %s)",
                     (general, colleague.user_id, sales_id, owner.user_id))
    doc = add_document(admin_db, sales_id, "영업 규정")
    updated = admin_db.execute("select updated_at from public.documents where id = %s", (doc,)).fetchone()
    assert updated is not None

    pool = create_pool(get_settings().database_url)
    await pool.open()
    try:
        cache = SemanticCache(PgCacheBackend(pool))
        vector = unit_vector(0, DIM)
        citation = Citation(n=1, chunk_id=uuid4(), document_id=doc, document_title="영업 규정",
                            heading_path=["영업 규정"], page_start=None, page_end=None, snippet="비밀")
        entry_id = await cache.store(
            owner.claims, question="q", standalone_query="q", embedding=vector, embedding_model="fake",
            answer="Sales 비밀 [1]", citations=[citation], team_ids=[general, sales_id],
            document_versions={doc: updated["updated_at"]}, model="m",
        )
        assert entry_id is not None
        hit, _ = await cache.lookup(owner.claims, vector, [sales_id, general], "fake")
        assert hit is not None  # the owner is in both teams

        # Colleague (General only) forging the {General, Sales} scope: RLS hides the entry.
        forged, _ = await cache.lookup(colleague.claims, vector, [general, sales_id], "fake")
        assert forged is None
        assert (await cache.lookup(colleague.claims, vector, [general], "fake"))[0] is None
        # Another company: nothing either.
        assert (await cache.lookup(outsider.claims, vector, [general, sales_id], "fake"))[0] is None
        # And nobody can write an entry for a team they are not in.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await cache.store(
                colleague.claims, question="q", standalone_query="q", embedding=vector, embedding_model="fake",
                answer="x [1]", citations=[citation], team_ids=[general, sales_id],
                document_versions={doc: updated["updated_at"]}, model="m",
            )
    finally:
        await pool.close()
        admin_db.execute("delete from public.organizations where id = %s", (colleague_old_org,))
