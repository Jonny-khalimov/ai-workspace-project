"""Step 9 against the local Supabase stack: column-level RLS on messages, document-scoped chat
+ cache key, signed URLs, the paged document list, team management rules and invites.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import json
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from apps.documents.chat import get_answer_service
from core.db import DbPool, get_pool
from core.llm.gateway import get_llm_gateway
from core.rag.cache import PgCacheBackend, SemanticCache
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import PgChatStore
from core.retrieval.search import SearchResult, SearchScores
from tests.conftest import SignedUpUser, auth_signup
from tests.fixtures.make_fixtures import make_pdf
from tests.rag.fakes import FakeSearcher, answer_gateway, response
from tests.retrieval.fakes import FakeEmbedProvider, fake_vector, make_embed_gateway
from tests.test_documents_integration import auth, team_of, upload
from tests.test_search_integration import add_chunk, add_document, org_of

pytestmark = pytest.mark.integration
settings = get_settings()
DIM = settings.embedding_dim
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]


# --- shared setup -------------------------------------------------------------------------


class World:
    """Fake searcher (no LLM quota) whose results point at REAL chunks."""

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
    answer, _ = answer_gateway("연차휴가는 15일입니다 [1].")
    embed, _ = make_embed_gateway(FakeEmbedProvider(), dim=DIM)

    def service(pool: DbPool = Depends(get_pool)) -> AnswerService:
        return AnswerService(answer, w.searcher, PgChatStore(pool), SemanticCache(PgCacheBackend(pool)), AnswerConfig())

    app.dependency_overrides[get_answer_service] = service
    app.dependency_overrides[get_llm_gateway] = lambda: embed  # uploads embed with a fake model
    try:
        yield w
    finally:
        app.dependency_overrides.pop(get_answer_service, None)
        app.dependency_overrides.pop(get_llm_gateway, None)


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


def done(events: list[tuple[str, Any]]) -> Any:
    return [data for event, data in events if event == "done"][-1]


def as_user(admin_db: Db, user: SignedUpUser, sql: str, params: tuple[Any, ...] = ()) -> list[DictRow]:
    """Run one statement AS the user (RLS + column privileges on), like the API does."""
    with admin_db.transaction():
        admin_db.execute("set local role authenticated")
        admin_db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(user.claims),))
        cur = admin_db.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
        admin_db.execute("reset role")
    return rows


def real_chunk(admin_db: Db, team_id: UUID, title: str = "취업규칙") -> tuple[UUID, UUID]:
    doc = add_document(admin_db, team_id, title)
    chunk = add_chunk(admin_db, doc, 0, "제10조(연차휴가) 15일의 유급휴가를 준다.", fake_vector("c", DIM), "제10조(연차휴가)")
    return doc, chunk


def new_team(admin_db: Db, org_id: UUID, name: str) -> UUID:
    row = admin_db.execute("insert into public.teams (org_id, name) values (%s, %s) returning id", (org_id, name)).fetchone()
    assert row is not None
    team_id: UUID = row["id"]
    return team_id


def detail_code(res: httpx.Response) -> str | None:
    detail = res.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else None


# --- 1. messages: column-level RLS --------------------------------------------------------


def test_owner_can_rate_but_never_rewrite_an_answer(
    client: TestClient, world: World, sign_up: SignUp, admin_db: Db
) -> None:
    user = sign_up("Column Corp")
    world.use(*real_chunk(admin_db, team_of(admin_db, user)))
    meta = chat(client, user)[0][1]
    answer_id, conversation_id = meta["assistant_message_id"], meta["conversation_id"]

    # Allowed: feedback columns (and the API endpoint that uses them).
    as_user(admin_db, user, "update public.messages set feedback = 1, feedback_comment = 'ok' where id = %s", (answer_id,))
    assert client.patch(f"/messages/{answer_id}/feedback", json={"value": -1}, headers=auth(user)).status_code == 204

    # Refused: content, citations, model, status, metadata, role, conversation_id.
    for column, value in [
        ("content", "'조작된 답변'"), ("citations", "'[]'::jsonb"), ("model", "'fake'"), ("status", "'complete'"),
        ("metadata", "'{}'::jsonb"), ("role", "'user'"), ("cache_hit", "true"),
    ]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, user, f"update public.messages set {column} = {value} where id = %s", (answer_id,))
    row = admin_db.execute("select content, model, feedback from public.messages where id = %s", (answer_id,)).fetchone()
    assert row is not None and row["content"] == "연차휴가는 15일입니다 [1]." and row["feedback"] == -1

    # Conversations: rename yes, moving it to another user / org no.
    as_user(admin_db, user, "update public.conversations set title = '새 제목' where id = %s", (conversation_id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_user(admin_db, user, "update public.conversations set user_id = %s where id = %s", (uuid4(), conversation_id))
    # New messages still move the conversation to the top (trigger runs as the user).
    chat(client, user, "그럼 3년이면요?", conversation_id=conversation_id)


def test_rename_conversation_via_api(client: TestClient, world: World, sign_up: SignUp, admin_db: Db) -> None:
    owner, other = sign_up("Rename Corp"), sign_up("Rename Other")
    world.use(*real_chunk(admin_db, team_of(admin_db, owner)))
    conversation_id = chat(client, owner)[0][1]["conversation_id"]
    res = client.patch(f"/conversations/{conversation_id}", json={"title": "  연차   문의 "}, headers=auth(owner))
    assert res.status_code == 200 and res.json()["title"] == "연차 문의"
    assert client.get("/conversations", headers=auth(owner)).json()[0]["title"] == "연차 문의"
    assert client.patch(f"/conversations/{conversation_id}", json={"title": "x"}, headers=auth(other)).status_code == 404


# --- 2. document scope + cache key ----------------------------------------------------------


def test_document_scoped_answers_never_mix_with_team_answers(
    client: TestClient, world: World, sign_up: SignUp, admin_db: Db
) -> None:
    user, outsider = sign_up("Scope Corp"), sign_up("Scope Outsider")
    team_id = team_of(admin_db, user)
    doc, chunk = real_chunk(admin_db, team_id)
    world.use(doc, chunk)

    assert done(chat(client, user, document_ids=[str(doc)]))["cache_hit"] is False
    assert world.searcher.document_scopes[-1] == [doc]
    entry = admin_db.execute("select scope, document_ids from public.answer_cache where org_id = %s",
                             (org_of(admin_db, team_id),)).fetchone()
    assert entry is not None and entry["document_ids"] == [doc] and f"docs:{doc}" in entry["scope"]

    # The same question over the whole team: a different key, so answered fresh ...
    assert done(chat(client, user))["cache_hit"] is False
    assert world.searcher.document_scopes[-1] is None
    # ... and each scope now hits only its own entry.
    assert done(chat(client, user, document_ids=[str(doc)]))["cache_hit"] is True
    assert done(chat(client, user))["cache_hit"] is True

    # Someone else's document: 404, no search at all.
    searches = world.searcher.searches
    res = client.post("/chat", json={"message": "q", "document_ids": [str(doc)]}, headers=auth(outsider))
    assert res.status_code == 404 and world.searcher.searches == searches


def test_regenerate_replaces_the_last_answer_and_skips_the_cache(
    client: TestClient, world: World, sign_up: SignUp, admin_db: Db
) -> None:
    user = sign_up("Regen Corp")
    world.use(*real_chunk(admin_db, team_of(admin_db, user)))
    chat(client, user)  # fills the cache
    events = chat(client, user)
    assert done(events)["cache_hit"] is True
    conversation_id = events[0][1]["conversation_id"]

    again = chat(client, user, conversation_id=conversation_id, regenerate=True)
    assert done(again)["cache_hit"] is False
    messages = client.get(f"/conversations/{conversation_id}/messages", headers=auth(user)).json()
    assert [m["role"] for m in messages] == ["user", "assistant"] and messages[1]["cache_hit"] is False


# --- 3. signed URLs -----------------------------------------------------------------------


def test_signed_urls_only_for_documents_the_user_can_read(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    owner, outsider, colleague = sign_up("Signed Corp"), sign_up("Signed Outsider"), sign_up("Signed Colleague")
    general = team_of(admin_db, owner)
    org = org_of(admin_db, general)
    secret_team = new_team(admin_db, org, "Secret")
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (secret_team, owner.user_id))
    # colleague: same company, General only.
    admin_db.execute("update public.profiles set org_id = %s where id = %s", (org, colleague.user_id))
    admin_db.execute("delete from public.team_members where user_id = %s", (colleague.user_id,))
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (general, colleague.user_id))

    doc = upload(client, owner, secret_team, "비밀 규정.pdf", make_pdf()).json()
    try:
        res = client.get(f"/documents/{doc['id']}/file-url", headers=auth(owner))
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["expires_in"] == settings.signed_url_ttl_s and "token=" in body["url"]
        pdf = httpx.get(body["url"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")  # no auth header needed

        download = client.get(f"/documents/{doc['id']}/file-url", params={"download": True}, headers=auth(owner)).json()
        saved = httpx.get(download["url"])
        assert "attachment" in saved.headers.get("content-disposition", "")

        for intruder in (outsider, colleague):  # other company / same company, other team
            assert client.get(f"/documents/{doc['id']}/file-url", headers=auth(intruder)).status_code == 404
        # A forged signed URL (wrong token) does not work.
        forged = body["url"].split("token=")[0] + "token=" + "x" * 40
        assert httpx.get(forged).status_code >= 400
    finally:
        client.delete(f"/documents/{doc['id']}", headers=auth(owner))


# --- 4. paged document list + bulk delete --------------------------------------------------


def test_document_list_filters_sorts_and_pages(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    user, other = sign_up("List Corp"), sign_up("List Other")
    team_id = team_of(admin_db, user)
    org = org_of(admin_db, team_id)
    rows = [("가 취업규칙", "pdf", 300, "ready"), ("나 출장 50%_규정", "docx", 100, "ready"),
            ("다 급여표", "xlsx", 200, "failed"), ("라 복지", "hwp", 400, "processing")]
    ids = []
    for title, file_type, size, status_ in rows:
        row = admin_db.execute(
            "insert into public.documents (org_id, team_id, title, file_type, file_size, status) "
            "values (%s, %s, %s, %s, %s, %s) returning id",
            (org, team_id, title, file_type, size, status_),
        ).fetchone()
        assert row is not None
        ids.append(str(row["id"]))

    def page(**params: Any) -> Any:
        res = client.get("/documents", params=params, headers=auth(user))
        assert res.status_code == 200, res.text
        return res.json()

    first = page(sort="title", order="asc", page_size=3)
    assert first["total"] == 4 and [d["title"] for d in first["items"]] == ["가 취업규칙", "나 출장 50%_규정", "다 급여표"]
    second = page(sort="title", order="asc", page_size=3, page=2)
    assert [d["title"] for d in second["items"]] == ["라 복지"] and second["total"] == 4
    assert page(page=9)["items"] == [] and page(page=9)["total"] == 4
    assert [d["title"] for d in page(sort="file_size", order="desc")["items"]][0] == "라 복지"
    assert [d["title"] for d in page(q="50%")["items"]] == ["나 출장 50%_규정"]  # % is literal
    assert page(q="%")["total"] == 1
    assert [d["file_type"] for d in page(file_type="xlsx")["items"]] == ["xlsx"]
    assert page(status="ready")["total"] == 2 and page(status="processing")["total"] == 1
    assert client.get("/documents", params={"sort": "id; drop table x"}, headers=auth(user)).status_code == 422
    assert client.get("/documents", headers=auth(other)).json()["total"] == 0  # RLS

    # Bulk delete: mine are deleted, a foreign id is reported as failed.
    res = client.post("/documents/bulk-delete", json={"document_ids": ids[:2] + [str(uuid4())]}, headers=auth(user))
    assert res.status_code == 200
    assert res.json()["deleted"] == ids[:2] and len(res.json()["failed"]) == 1
    assert page()["total"] == 2


def test_suggestions_come_from_headings(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Suggest Corp")
    team_id = team_of(admin_db, user)
    assert client.get("/documents/suggestions", headers=auth(user)).json() == {"questions": []}
    real_chunk(admin_db, team_id)
    res = client.get("/documents/suggestions", params={"team_id": str(team_id)}, headers=auth(user))
    assert res.json() == {"questions": ["제10조(연차휴가)에 대해 알려줘"]}


# --- 5. teams + roles ------------------------------------------------------------------------


def make_member(admin_db: Db, user: SignedUpUser, org: UUID, team_ids: list[UUID]) -> UUID:
    """Move a freshly signed-up user into `org` as a plain member. Returns their old org id."""
    old = admin_db.execute("select org_id from public.profiles where id = %s", (user.user_id,)).fetchone()
    assert old is not None
    admin_db.execute("update public.profiles set org_id = %s, role = 'member' where id = %s", (org, user.user_id))
    admin_db.execute("delete from public.team_members where user_id = %s", (user.user_id,))
    for team_id in team_ids:
        admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team_id, user.user_id))
    old_org: UUID = old["org_id"]
    return old_org


def test_members_cannot_manage_teams_or_invites(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, member = sign_up("Rules Corp"), sign_up("Rules Member")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    old_org = make_member(admin_db, member, org, [general])
    try:
        # API
        assert client.post("/teams", json={"name": "Hack"}, headers=auth(member)).status_code == 403
        assert client.patch(f"/teams/{general}", json={"name": "x"}, headers=auth(member)).status_code == 403
        assert client.delete(f"/teams/{general}", headers=auth(member)).status_code == 403
        assert client.put(f"/teams/{general}/members/{member.user_id}", headers=auth(member)).status_code == 403
        res = client.post("/invites", json={"team_ids": [str(general)]}, headers=auth(member))
        assert res.status_code == 403
        assert client.get("/members", headers=auth(member)).status_code == 403
        assert client.patch(f"/members/{member.user_id}/role", json={"role": "admin"}, headers=auth(member)).status_code == 403
        # Directly in the database (bypassing our API): refused too.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, member, "insert into public.teams (org_id, name) values (%s, 'Hack')", (org,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, member, "insert into public.invites (org_id, token_hash, team_ids, created_by) "
                    "values (%s, %s, %s, %s)", (org, "a" * 64, [general], member.user_id))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, member, "update public.profiles set role = 'admin' where id = %s", (member.user_id,))
        with pytest.raises(psycopg.Error, match="not_admin"):
            as_user(admin_db, member, "select public.set_member_role(%s, 'admin')", (member.user_id,))
        assert as_user(admin_db, member, "select * from public.invites") == []
        assert as_user(admin_db, member, "select * from public.org_members()") == []
    finally:
        admin_db.execute("delete from public.organizations where id = %s", (old_org,))


def test_team_rules_for_admins(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, member = sign_up("Admin Corp"), sign_up("Admin Member")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    old_org = make_member(admin_db, member, org, [general])
    try:
        created = client.post("/teams", json={"name": "  Sales  "}, headers=auth(admin))
        assert created.status_code == 201 and created.json()["name"] == "Sales"
        sales = created.json()["id"]
        assert client.post("/teams", json={"name": "Sales"}, headers=auth(admin)).status_code == 409
        assert client.patch(f"/teams/{sales}", json={"name": "영업팀"}, headers=auth(admin)).json()["name"] == "영업팀"

        res = client.patch(f"/teams/{general}", json={"name": "Other"}, headers=auth(admin))
        assert res.status_code == 409 and detail_code(res) == "general_team_protected"
        res = client.delete(f"/teams/{general}", headers=auth(admin))
        assert res.status_code == 409 and detail_code(res) == "general_team_protected"

        # Members: add, count, remove.
        assert client.put(f"/teams/{sales}/members/{member.user_id}", headers=auth(admin)).status_code == 204
        teams = {t["name"]: t for t in client.get("/teams", headers=auth(admin)).json()}
        assert teams["영업팀"]["member_count"] == 1 and teams["영업팀"]["is_member"] is False
        assert client.put(f"/teams/{sales}/members/{uuid4()}", headers=auth(admin)).status_code == 404
        members = {m["user_id"]: m for m in client.get("/members", headers=auth(admin)).json()}
        assert members[str(member.user_id)]["email"] == member.email
        assert set(members[str(member.user_id)]["team_ids"]) == {str(general), sales}

        # A team with documents can't be deleted (its files would be orphaned).
        doc = add_document(admin_db, UUID(sales), "영업 자료")
        res = client.delete(f"/teams/{sales}", headers=auth(admin))
        assert res.status_code == 409 and detail_code(res) == "team_has_documents"
        admin_db.execute("delete from public.documents where id = %s", (doc,))
        assert client.delete(f"/teams/{sales}/members/{member.user_id}", headers=auth(admin)).status_code == 204
        assert client.delete(f"/teams/{sales}", headers=auth(admin)).status_code == 204

        # Roles: promote, then the last-admin rule.
        assert client.patch(f"/members/{member.user_id}/role", json={"role": "admin"}, headers=auth(admin)).status_code == 204
        assert client.patch(f"/members/{admin.user_id}/role", json={"role": "member"}, headers=auth(member)).status_code == 204
        res = client.patch(f"/members/{member.user_id}/role", json={"role": "member"}, headers=auth(member))
        assert res.status_code == 409 and detail_code(res) == "last_admin"
        # Another company's user can't be touched.
        outsider = sign_up("Admin Outsider")
        res = client.patch(f"/members/{outsider.user_id}/role", json={"role": "member"}, headers=auth(member))
        assert res.status_code == 404
    finally:
        admin_db.execute("delete from public.organizations where id = %s", (old_org,))


def test_last_team_cannot_be_deleted_in_the_database(sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Last Team Corp")
    general = team_of(admin_db, admin)
    admin_db.execute("update public.teams set name = 'General' where id = %s", (general,))  # superuser: allowed
    with pytest.raises(psycopg.Error, match="general_team_protected"):
        as_user(admin_db, admin, "delete from public.teams where id = %s", (general,))


# --- 6. invites ------------------------------------------------------------------------------


def create_invite(client: TestClient, admin: SignedUpUser, team_ids: list[UUID], role: str = "member") -> tuple[str, str]:
    res = client.post("/invites", json={"team_ids": [str(t) for t in team_ids], "role": role}, headers=auth(admin))
    assert res.status_code == 201, res.text
    body = res.json()
    token = body["url"].rsplit("/invite/", 1)[1]
    return body["invite"]["id"], token


def test_invited_user_joins_the_right_org_and_teams_and_sees_only_their_documents(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin = sign_up("Invite Corp")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    sales = new_team(admin_db, org, "Sales")
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (sales, admin.user_id))
    add_document(admin_db, general, "경영 비밀")
    add_document(admin_db, sales, "영업 매뉴얼")

    invite_id, token = create_invite(client, admin, [sales])
    stored = admin_db.execute("select token_hash from public.invites where id = %s", (invite_id,)).fetchone()
    assert stored is not None and token not in json.dumps(stored)  # only the hash is stored
    db_hash = admin_db.execute("select public.invite_token_hash(%s) as h", (token,)).fetchone()
    assert db_hash is not None and db_hash["h"] == stored["token_hash"]  # Python and SQL agree

    preview = client.post("/invites/lookup", json={"token": token})  # logged out
    assert preview.status_code == 200
    assert preview.json() | {"expires_at": None} == {
        "organization_name": "Invite Corp", "role": "member", "team_names": ["Sales"], "expires_at": None,
        "status": "valid",
    }

    orgs_before = admin_db.execute("select count(*) as n from public.organizations").fetchone()
    invited = sign_up("Ignored Company Name", invite_token=token)
    orgs_after = admin_db.execute("select count(*) as n from public.organizations").fetchone()
    assert orgs_before == orgs_after  # NO new organization for the invited user

    profile = admin_db.execute("select org_id, role from public.profiles where id = %s", (invited.user_id,)).fetchone()
    assert profile == {"org_id": org, "role": "member"}
    teams = admin_db.execute("select team_id from public.team_members where user_id = %s", (invited.user_id,)).fetchall()
    assert [t["team_id"] for t in teams] == [sales]
    meta = admin_db.execute("select raw_user_meta_data from auth.users where id = %s", (invited.user_id,)).fetchone()
    assert meta is not None and "invite_token" not in meta["raw_user_meta_data"]

    listed = client.get("/documents", headers=auth(invited)).json()
    assert [d["title"] for d in listed["items"]] == ["영업 매뉴얼"]  # Sales only, not General's
    me = client.get("/me", headers=auth(invited)).json()
    assert me["organization"]["id"] == str(org) and [t["name"] for t in me["teams"]] == ["Sales"]

    # The link is single-use.
    assert client.post("/invites/lookup", json={"token": token}).json()["status"] == "used"
    reuse = auth_signup(f"test-{uuid4().hex[:12]}@example.com", {"full_name": "x", "invite_token": token})
    assert reuse.status_code >= 400
    statuses = {i["id"]: i["status"] for i in client.get("/invites", headers=auth(admin)).json()}
    assert statuses[invite_id] == "used"


def test_expired_revoked_and_unknown_invites_fail(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, joiner = sign_up("Expire Corp"), sign_up("Expire Joiner")
    general = team_of(admin_db, admin)

    expired_id, expired = create_invite(client, admin, [general])
    admin_db.execute("update public.invites set expires_at = now() - interval '1 minute' where id = %s", (expired_id,))
    assert client.post("/invites/lookup", json={"token": expired}).json()["status"] == "expired"
    res = client.post("/invites/accept", json={"token": expired}, headers=auth(joiner))
    assert res.status_code == 410 and detail_code(res) == "invite_expired"
    signup = auth_signup(f"test-{uuid4().hex[:12]}@example.com", {"full_name": "x", "invite_token": expired})
    assert signup.status_code >= 400  # the trigger refuses: no account, no stray organization

    revoked_id, revoked = create_invite(client, admin, [general])
    assert client.delete(f"/invites/{revoked_id}", headers=auth(admin)).status_code == 204
    assert client.delete(f"/invites/{revoked_id}", headers=auth(admin)).status_code == 404  # already revoked
    res = client.post("/invites/accept", json={"token": revoked}, headers=auth(joiner))
    assert res.status_code == 410 and detail_code(res) == "invite_revoked"

    res = client.post("/invites/lookup", json={"token": "x" * 43})
    assert res.status_code == 404
    assert client.post("/invites/accept", json={"token": "x" * 43}, headers=auth(joiner)).status_code == 404

    # A team of another company can't be put into an invite.
    other = sign_up("Expire Other")
    res = client.post("/invites", json={"team_ids": [str(team_of(admin_db, other))]}, headers=auth(admin))
    assert res.status_code == 403
    # Max 7 days, even for the database itself.
    with pytest.raises(psycopg.errors.CheckViolation):
        admin_db.execute("update public.invites set expires_at = created_at + interval '8 days' where id = %s",
                         (revoked_id,))


def test_logged_in_user_accepts_and_leaves_their_empty_workspace(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin, solo, busy = sign_up("Accept Corp"), sign_up("Solo Corp"), sign_up("Busy Corp")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    solo_old_org = org_of(admin_db, team_of(admin_db, solo))

    _, token = create_invite(client, admin, [general], role="admin")
    res = client.post("/invites/accept", json={"token": token}, headers=auth(solo))
    assert res.status_code == 200 and res.json()["organization_id"] == str(org)
    profile = admin_db.execute("select org_id, role from public.profiles where id = %s", (solo.user_id,)).fetchone()
    assert profile == {"org_id": org, "role": "admin"}
    gone = admin_db.execute("select count(*) as n from public.organizations where id = %s", (solo_old_org,)).fetchone()
    assert gone == {"n": 0}  # the empty one-person workspace was removed

    # An account whose company has documents can't be moved (that would lose them).
    add_document(admin_db, team_of(admin_db, busy), "중요 문서")
    _, token2 = create_invite(client, admin, [general])
    res = client.post("/invites/accept", json={"token": token2}, headers=auth(busy))
    assert res.status_code == 409 and detail_code(res) == "invite_other_org"
    assert client.post("/invites/lookup", json={"token": token2}).json()["status"] == "valid"  # not used up
