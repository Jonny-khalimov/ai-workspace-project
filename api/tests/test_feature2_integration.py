"""Feature 2 against the local Supabase stack: private documents (RLS), the answer language
setting and document translation (cache by version, daily limit, llm_calls, downloads).

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import asyncio
import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.storage import StorageClient, StorageError
from core.translation.languages import ENGLISH
from tests.conftest import SignedUpUser
from tests.fixtures.make_fixtures import make_rules_docx
from tests.test_documents_integration import SignUp, auth, team_of
from tests.test_worker_keys_integration import add_worker

pytestmark = pytest.mark.integration
settings = get_settings()
Db = psycopg.Connection[DictRow]


@pytest.fixture
def client() -> Iterator[TestClient]:
    # LLM_MODE=fake for everything (embeddings and the "translate" chain): no real quota used.
    gateway = LLMGateway.from_settings(settings.model_copy(update={"llm_mode": "fake"}))
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    try:
        with TestClient(app) as test_client:
            # Usage rows (llm_calls) are written like in the app, in small fast batches.
            gateway.attach_database(app.state.db_pool, usage_batch_size=1, usage_flush_interval_s=0.05)
            yield test_client
            assert test_client.portal is not None
            test_client.portal.call(gateway.usage_sink.aclose)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def uploads(client: TestClient) -> Iterator[list[tuple[SignedUpUser, str]]]:
    created: list[tuple[SignedUpUser, str]] = []
    yield created
    for user, document_id in created:
        client.delete(f"/documents/{document_id}", headers=auth(user))


def upload_rules(client: TestClient, user: SignedUpUser, team_id: UUID, *, visibility: str = "team",
                 name: str = "취업규칙.docx") -> dict[str, Any]:
    res = client.post(
        "/documents", headers=auth(user), data={"team_id": str(team_id), "visibility": visibility},
        files={"file": (name, make_rules_docx(), "application/octet-stream")},
    )
    assert res.status_code == 202, res.text
    doc = client.get(f"/documents/{res.json()['id']}", headers=auth(user)).json()
    assert doc["status"] == "ready", doc
    return doc


def chunk_ids(admin_db: Db, document_id: str) -> list[UUID]:
    return [r["id"] for r in admin_db.execute("select id from public.chunks where document_id = %s", (document_id,))]


def visible_as(admin_db: Db, user: SignedUpUser, sql: str, *params: object) -> int:
    """Count rows the user can see through RLS (as the `authenticated` role with their JWT claims)."""
    import json

    with admin_db.transaction():
        admin_db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(user.claims),))
        admin_db.execute("set local role authenticated")
        row = admin_db.execute(sql, params).fetchone()
        admin_db.execute("reset role")
    assert row is not None
    return int(row["n"])


def wait_for_llm_calls(admin_db: Db, document_id: str) -> int:
    """llm_calls rows are written in the background (batched): wait up to 5 seconds."""
    for _ in range(50):
        row = admin_db.execute(
            "select count(*) n from public.llm_calls where task = 'translate' and document_id = %s", (document_id,)
        ).fetchone()
        if row is not None and row["n"]:
            return int(row["n"])
        time.sleep(0.1)
    return 0


# ---- private documents ------------------------------------------------------------------------


def test_private_documents_are_only_for_their_owner(
    client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]
) -> None:
    admin = sign_up("Private Docs Co")
    team = team_of(admin_db, admin)
    worker = add_worker(client, sign_up, admin, [team])
    teammate = add_worker(client, sign_up, admin, [team])

    doc = upload_rules(client, worker, team, visibility="private", name="내 계약서.docx")
    uploads.append((worker, doc["id"]))
    assert doc["private"] is True and doc["owner_id"] == str(worker.user_id)
    chunks = chunk_ids(admin_db, doc["id"])
    assert chunks  # parsed, chunked and indexed like a team document

    # The owner sees it under "My documents", not in the team list.
    mine = client.get("/documents", params={"scope": "private"}, headers=auth(worker)).json()
    assert [d["id"] for d in mine["items"]] == [doc["id"]]
    team_list = client.get("/documents", headers=auth(worker)).json()
    assert doc["id"] not in [d["id"] for d in team_list["items"]]

    # Admin and teammate: not in lists, not readable, chunks hidden by RLS, storage refused.
    for other in (admin, teammate):
        assert client.get(f"/documents/{doc['id']}", headers=auth(other)).status_code == 404
        for scope in ("team", "private"):
            listed = client.get("/documents", params={"scope": scope}, headers=auth(other)).json()
            assert doc["id"] not in [d["id"] for d in listed["items"]]
        assert visible_as(admin_db, other, "select count(*) n from public.documents where id = %s", doc["id"]) == 0
        assert visible_as(admin_db, other, "select count(*) n from public.chunks where document_id = %s",
                          doc["id"]) == 0
        snippet = client.post("/translations/snippet", headers=auth(other),
                              json={"chunk_id": str(chunks[0]), "target_language": "en"})
        assert snippet.status_code == 404
        started = client.post(f"/documents/{doc['id']}/translations/en", headers=auth(other))
        assert started.status_code == 404
    assert visible_as(admin_db, worker, "select count(*) n from public.chunks where document_id = %s",
                      doc["id"]) == len(chunks)

    path = admin_db.execute("select file_path from public.documents where id = %s", (doc["id"],)).fetchone()
    assert path is not None and f"/private/{worker.user_id}/" in path["file_path"]

    async def download_as(user: SignedUpUser) -> bytes:
        storage = StorageClient(settings.supabase_url, settings.supabase_publishable_key, "documents")
        try:
            return await storage.download(path["file_path"], access_token=user.access_token)
        finally:
            await storage.aclose()

    assert asyncio.run(download_as(worker))
    with pytest.raises(StorageError):
        asyncio.run(download_as(admin))

    # Team search (the /search endpoint and the chat without the toggle) never returns it.
    for user in (worker, admin):
        found = client.post("/search", headers=auth(user), json={"query": "연차휴가", "rewrite": False,
                                                                    "rerank": False}).json()
        assert doc["id"] not in {r["document_id"] for r in found["results"]}

    # The admin dashboard's document list does not show it either.
    rows = admin_db.execute("select count(*) n from public.documents where id = %s and owner_id is not null",
                            (doc["id"],)).fetchone()
    assert rows is not None and rows["n"] == 1
    seen = visible_as(admin_db, admin, "select count(*) n from public.admin_document_rows() d where d.id = %s",
                      doc["id"])
    assert seen == 0


def test_owner_id_cannot_be_changed_to_make_a_document_private(
    client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]
) -> None:
    admin = sign_up("Immutable Owner Co")
    team = team_of(admin_db, admin)
    doc = upload_rules(client, admin, team)
    uploads.append((admin, doc["id"]))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        admin_db.execute("update public.documents set owner_id = %s where id = %s", (admin.user_id, doc["id"]))


# ---- answer language --------------------------------------------------------------------------


def test_answer_language_is_saved_per_user(client: TestClient, sign_up: SignUp) -> None:
    me, other = sign_up("Lang Co"), sign_up("Other Lang Co")
    assert client.get("/me", headers=auth(me)).json()["answer_language"] == "auto"
    res = client.patch("/me/preferences", headers=auth(me), json={"answer_language": "en"})
    assert res.status_code == 200, res.text
    assert client.get("/me", headers=auth(me)).json()["answer_language"] == "en"
    assert client.get("/me", headers=auth(other)).json()["answer_language"] == "auto"
    bad = client.patch("/me/preferences", headers=auth(me), json={"answer_language": "fr"})
    assert bad.status_code == 422


def test_english_mode_chat_answers_in_english_with_korean_citations(
    client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]
) -> None:
    user = sign_up("English Chat Co")
    team = team_of(admin_db, user)
    doc = upload_rules(client, user, team)
    uploads.append((user, doc["id"]))
    client.patch("/me/preferences", headers=auth(user), json={"answer_language": "en"})
    res = client.post("/chat", headers=auth(user), json={"message": "연차휴가는 며칠이에요?"})
    assert res.status_code == 200, res.text
    events = {block.split("\n")[0].removeprefix("event: "): block for block in res.text.strip().split("\n\n")}
    assert '"answer_language": "en"' in events["done"] or '"answer_language":"en"' in events["done"]
    assert "제" in events["citations"]  # the citation still points at the Korean original


# ---- translation ------------------------------------------------------------------------------


def test_translation_is_cached_per_version_logged_and_downloadable(
    client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]
) -> None:
    admin = sign_up("Translate Co")
    team = team_of(admin_db, admin)
    doc = upload_rules(client, admin, team)
    uploads.append((admin, doc["id"]))
    base = f"/documents/{doc['id']}/translations/en"

    estimate = client.get(f"{base}/estimate", headers=auth(admin)).json()
    assert estimate["estimated_calls"] >= 1 and estimate["cached"] is False and estimate["too_large"] is False
    assert client.get(base, headers=auth(admin)).status_code == 404

    started = client.post(base, headers=auth(admin))
    assert started.status_code == 202, started.text
    # TestClient runs the background job before returning: it is finished now.
    done = client.get(base, headers=auth(admin)).json()
    assert done["status"] == "done", done
    assert done["done_blocks"] == done["total_blocks"] > 0
    texts = [b["text"] for b in done["blocks"]]
    assert any(t.startswith("Article ") and "(제" in t for t in texts)  # 제N조 → Article N (제N조)
    assert done["llm_calls"] >= 1

    assert wait_for_llm_calls(admin_db, doc["id"]) >= 1  # the admin dashboard counts these

    # Same version again: served from the cache, no new job.
    again = client.post(base, headers=auth(admin))
    assert again.status_code == 200 and again.json()["status"] == "done"
    assert client.get(f"{base}/estimate", headers=auth(admin)).json()["cached"] is True

    md = client.get(f"{base}/download", params={"format": "md"}, headers=auth(admin))
    assert md.status_code == 200 and ENGLISH.disclaimer in md.text
    docx = client.get(f"{base}/download", params={"format": "docx"}, headers=auth(admin))
    assert docx.status_code == 200 and docx.content[:2] == b"PK"
    assert "filename*=UTF-8''" in docx.headers["content-disposition"]

    # A new document version (reprocessed): the old translation no longer applies.
    admin_db.execute("update public.documents set updated_at = now() + interval '1 second' where id = %s",
                     (doc["id"],))
    assert client.get(base, headers=auth(admin)).status_code == 404
    assert client.get(f"{base}/estimate", headers=auth(admin)).json()["cached"] is False


def test_daily_translation_limit(client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]) -> None:
    admin = sign_up("Limit Co")
    team = team_of(admin_db, admin)
    doc = upload_rules(client, admin, team)
    uploads.append((admin, doc["id"]))
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update={"translation_daily_limit": 1})
    base = f"/documents/{doc['id']}/translations/en"
    assert client.post(base, headers=auth(admin)).status_code == 202
    admin_db.execute("update public.documents set updated_at = now() + interval '1 second' where id = %s",
                     (doc["id"],))
    limited = client.post(base, headers=auth(admin))
    assert limited.status_code == 429 and limited.json()["detail"]["code"] == "translation_daily_limit"


def test_teammate_snippet_translation_is_cached(
    client: TestClient, sign_up: SignUp, admin_db: Db, uploads: list[Any]
) -> None:
    admin = sign_up("Snippet Co")
    team = team_of(admin_db, admin)
    worker = add_worker(client, sign_up, admin, [team])
    doc = upload_rules(client, admin, team)
    uploads.append((admin, doc["id"]))
    chunk = str(chunk_ids(admin_db, doc["id"])[0])
    first = client.post("/translations/snippet", headers=auth(worker), json={"chunk_id": chunk, "target_language": "en"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["cached"] is False and body["source"] and body["translation"]
    second = client.post("/translations/snippet", headers=auth(worker), json={"chunk_id": chunk,
                                                                                "target_language": "en"})
    assert second.json()["cached"] is True and second.json()["translation"] == body["translation"]


def test_admins_manage_company_glossary_terms(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Glossary Co")
    team = team_of(admin_db, admin)
    worker = add_worker(client, sign_up, admin, [team])
    added = client.post("/glossary", headers=auth(admin), json={"source_term": "리프레시휴가",
                                                                 "target_term": "refresh leave"})
    assert added.status_code in (200, 201), added.text
    terms = client.get("/glossary", headers=auth(worker)).json()
    assert any(t["source_term"] == "리프레시휴가" and t["company"] for t in terms["terms"])
    refused = client.post("/glossary", headers=auth(worker), json={"source_term": "a", "target_term": "b"})
    assert refused.status_code == 403
