"""Document upload end to end against the local Supabase stack (DB + Storage).

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings, get_settings
from app.main import app
from core.llm.gateway import get_llm_gateway
from core.storage import StorageClient, StorageError, StorageNotFoundError
from tests.conftest import SignedUpUser
from tests.fixtures.make_fixtures import make_docx, make_pdf, make_rules_docx
from tests.retrieval.fakes import FakeEmbedProvider, make_embed_gateway

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SignUp = Callable[[str], SignedUpUser]
settings = get_settings()


def auth(user: SignedUpUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.access_token}"}


def team_of(admin_db: psycopg.Connection[DictRow], user: SignedUpUser, name: str = "General") -> UUID:
    row = admin_db.execute(
        "select t.id from public.teams t join public.profiles p on p.org_id = t.org_id "
        "where p.id = %s and t.name = %s",
        (user.user_id, name),
    ).fetchone()
    assert row is not None
    team_id: UUID = row["id"]
    return team_id


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Uploads now also embed chunks: use a fake embedding provider, never the real quota.
    fake_gateway, _ = make_embed_gateway(FakeEmbedProvider(), dim=settings.embedding_dim)
    app.dependency_overrides[get_llm_gateway] = lambda: fake_gateway
    try:
        with TestClient(app) as test_client:  # runs the lifespan: DB pool, storage client
            yield test_client
    finally:
        app.dependency_overrides.pop(get_llm_gateway, None)


@pytest.fixture
def uploads(client: TestClient) -> Iterator[list[tuple[SignedUpUser, str]]]:
    """Documents created in a test; deleted through the API afterwards (removes Storage files too)."""
    created: list[tuple[SignedUpUser, str]] = []
    yield created
    for user, document_id in created:
        client.delete(f"/documents/{document_id}", headers=auth(user))


def upload(
    client: TestClient, user: SignedUpUser, team_id: UUID, filename: str, data: bytes
) -> Any:
    return client.post(
        "/documents",
        headers=auth(user),
        data={"team_id": str(team_id)},
        files={"file": (filename, data, "application/octet-stream")},
    )


def storage_as(user: SignedUpUser) -> tuple[StorageClient, str]:
    return StorageClient(settings.supabase_url, settings.supabase_publishable_key, "documents"), user.access_token


# --- happy path --------------------------------------------------------------------


def test_upload_pdf_then_ready_then_text(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    user = sign_up("Docs Inc")
    team_id = team_of(admin_db, user)

    response = upload(client, user, team_id, "연차휴가 지침.pdf", make_pdf())
    assert response.status_code == 202, response.text
    doc = response.json()
    uploads.append((user, doc["id"]))
    assert doc["title"] == "연차휴가 지침"
    assert doc["file_type"] == "pdf" and doc["status"] == "processing"

    # TestClient runs background tasks before returning, so processing is done now.
    doc = client.get(f"/documents/{doc['id']}", headers=auth(user)).json()
    assert doc["status"] == "ready", doc
    assert doc["page_count"] == 2
    assert doc["uploaded_by_name"] == user.full_name

    text = client.get(f"/documents/{doc['id']}/text", headers=auth(user)).json()
    assert text["file_type"] == "pdf"
    assert {b["page_number"] for b in text["blocks"]} == {1, 2}
    assert any(b["type"] == "table" and "| 구분 |" in b["text"] for b in text["blocks"])

    listed = client.get("/documents", params={"team_id": str(team_id)}, headers=auth(user)).json()
    assert [d["id"] for d in listed["items"]] == [doc["id"]] and listed["total"] == 1


def test_upload_real_hwp_with_nfd_filename(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    import unicodedata

    user = sign_up("Hangul Co")
    team_id = team_of(admin_db, user)
    nfd_name = unicodedata.normalize("NFD", "누리 보도자료.hwp")  # how macOS sends it

    response = upload(client, user, team_id, nfd_name, (FIXTURES / "sample.hwp").read_bytes())
    assert response.status_code == 202, response.text
    doc = response.json()
    uploads.append((user, doc["id"]))
    assert doc["title"] == "누리 보도자료"  # stored as NFC
    assert doc["title"] == unicodedata.normalize("NFC", doc["title"])

    text = client.get(f"/documents/{doc['id']}/text", headers=auth(user)).json()
    joined = "\n".join(b["text"] for b in text["blocks"])
    assert "누리" in joined and "과학기술정보통신부" in joined


def test_garbled_korean_filename_is_repaired_on_upload(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    import unicodedata

    user = sign_up("Mojibake Inc")
    # A file saved with a broken name (UTF-8 read as Latin-1), stored by macOS in NFD.
    garbled = unicodedata.normalize("NFD", "(붙임1)_2023학년도_계획.hwp".encode("utf-8").decode("latin-1"))
    response = upload(client, user, team_of(admin_db, user), garbled, (FIXTURES / "sample-report.hwp").read_bytes())
    assert response.status_code == 202, response.text
    uploads.append((user, response.json()["id"]))
    assert response.json()["title"] == "(붙임1)_2023학년도_계획"


def test_reprocess_and_delete(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Cleanup Ltd")
    team_id = team_of(admin_db, user)
    doc = upload(client, user, team_id, "guide.docx", make_docx()).json()

    reprocessed = client.post(f"/documents/{doc['id']}/reprocess", headers=auth(user))
    assert reprocessed.status_code == 202
    assert client.get(f"/documents/{doc['id']}", headers=auth(user)).json()["status"] == "ready"

    file_path = admin_db.execute("select file_path from public.documents where id = %s", (doc["id"],)).fetchone()
    assert file_path is not None

    assert client.delete(f"/documents/{doc['id']}", headers=auth(user)).status_code == 204
    assert client.get(f"/documents/{doc['id']}", headers=auth(user)).status_code == 404
    left = admin_db.execute(
        "select count(*) as n from storage.objects where bucket_id = 'documents' and name like %s",
        (file_path["file_path"].rsplit("/", 1)[0] + "/%",),
    ).fetchone()
    assert left is not None and left["n"] == 0  # the file AND parsed.json are gone


# --- validation ------------------------------------------------------------------------


def test_duplicate_in_same_team_returns_409_with_existing_id(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    user = sign_up("Dup Corp")
    team_id = team_of(admin_db, user)
    data = make_pdf()
    first = upload(client, user, team_id, "a.pdf", data).json()
    uploads.append((user, first["id"]))

    second = upload(client, user, team_id, "same-content-other-name.pdf", data)
    assert second.status_code == 409
    assert second.json()["detail"]["document_id"] == first["id"]


def test_wrong_type_too_big_and_not_my_team(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Validation GmbH")
    other = sign_up("Other Org")
    team_id = team_of(admin_db, user)

    fake_pdf = upload(client, user, team_id, "report.pdf", make_docx())  # a ZIP named .pdf
    assert fake_pdf.status_code == 415
    assert "actually a DOCX" in fake_pdf.json()["detail"]

    app.dependency_overrides[get_settings] = lambda: Settings(max_upload_mb=1)
    try:
        too_big = upload(client, user, team_id, "big.pdf", b"%PDF-1.7\n" + b"0" * 1_200_000)
    finally:
        app.dependency_overrides.pop(get_settings)
    assert too_big.status_code == 413

    foreign = upload(client, other, team_id, "a.pdf", make_pdf())  # someone else's team
    assert foreign.status_code == 403


# --- isolation: other org, and same org but other team ------------------------------


@pytest.mark.anyio
async def test_other_org_cannot_read_file_or_text(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    owner = sign_up("Owner Org")
    intruder = sign_up("Intruder Org")
    doc = upload(client, owner, team_of(admin_db, owner), "secret.pdf", make_pdf()).json()
    uploads.append((owner, doc["id"]))
    paths = admin_db.execute(
        "select file_path, parsed_path from public.documents where id = %s", (doc["id"],)
    ).fetchone()
    assert paths is not None and paths["parsed_path"]

    # Through our API: the document simply does not exist for them.
    assert client.get(f"/documents/{doc['id']}", headers=auth(intruder)).status_code == 404
    assert client.get(f"/documents/{doc['id']}/text", headers=auth(intruder)).status_code == 404
    assert client.delete(f"/documents/{doc['id']}", headers=auth(intruder)).status_code == 404

    # Straight to Supabase Storage with their own token: the policies refuse.
    storage, token = storage_as(intruder)
    try:
        for path in (paths["file_path"], paths["parsed_path"]):
            with pytest.raises(StorageNotFoundError):
                await storage.download(path, access_token=token)
        with pytest.raises(StorageError):  # cannot write into the owner's folder either
            await storage.upload(
                paths["file_path"].rsplit("/", 1)[0] + "/evil.pdf", b"%PDF-", content_type="application/pdf",
                access_token=token,
            )
    finally:
        await storage.aclose()


@pytest.mark.anyio
async def test_same_org_other_team_cannot_read_file(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    user = sign_up("Two Teams Inc")
    org_id = admin_db.execute("select org_id from public.profiles where id = %s", (user.user_id,)).fetchone()
    assert org_id is not None
    team_x = admin_db.execute(
        "insert into public.teams (org_id, name) values (%s, 'Team X') returning id", (org_id["org_id"],)
    ).fetchone()
    assert team_x is not None

    # Join Team X, upload there, then leave Team X.
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team_x["id"], user.user_id))
    doc = upload(client, user, team_x["id"], "team-x.pdf", make_pdf()).json()
    assert client.get(f"/documents/{doc['id']}", headers=auth(user)).json()["status"] == "ready"
    paths = admin_db.execute("select file_path from public.documents where id = %s", (doc["id"],)).fetchone()
    assert paths is not None
    admin_db.execute(
        "delete from public.team_members where team_id = %s and user_id = %s", (team_x["id"], user.user_id)
    )

    assert client.get(f"/documents/{doc['id']}/text", headers=auth(user)).status_code == 404
    storage, token = storage_as(user)
    try:
        with pytest.raises(StorageNotFoundError):
            await storage.download(paths["file_path"], access_token=token)
    finally:
        await storage.aclose()

    # Re-join so the cleanup can delete the document and its files through the API.
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team_x["id"], user.user_id))
    uploads.append((user, doc["id"]))


# --- Step 5: chunks -----------------------------------------------------------------------


def test_upload_saves_chunks_and_reprocess_replaces_them(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    user = sign_up("Rules Corp")
    team_id = team_of(admin_db, user)
    doc = upload(client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    uploads.append((user, doc["id"]))

    doc = client.get(f"/documents/{doc['id']}", headers=auth(user)).json()
    assert doc["status"] == "ready", doc
    chunks = client.get(f"/documents/{doc['id']}/chunks", headers=auth(user)).json()
    assert len(chunks) == doc["chunk_count"] > 10
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))
    article10 = [c for c in chunks if c["heading_path"][-1:] == ["제10조(연차휴가)"]]
    assert {c["chunk_type"] for c in article10} == {"text", "table"}
    assert article10[0]["heading_path"] == ["취업규칙", "제3장 휴가 및 경비", "제10조(연차휴가)"]

    # org_id/team_id come from the document; Step 6 fills embedding and content_morphs.
    rows = admin_db.execute(
        "select distinct c.org_id, c.team_id, c.embedding is null as no_embedding, c.content_morphs is null as no_morphs "
        "from public.chunks c where c.document_id = %s",
        (doc["id"],),
    ).fetchall()
    assert rows == [{"org_id": UUID(doc["org_id"]), "team_id": team_id, "no_embedding": False, "no_morphs": False}]

    # Reprocess twice: the chunks are replaced, never duplicated.
    for _ in range(2):
        assert client.post(f"/documents/{doc['id']}/reprocess", headers=auth(user)).status_code == 202
    count = admin_db.execute("select count(*) as n from public.chunks where document_id = %s", (doc["id"],)).fetchone()
    assert count is not None and count["n"] == len(chunks)
    again = client.get(f"/documents/{doc['id']}/chunks", headers=auth(user)).json()
    assert [c["content"] for c in again] == [c["content"] for c in chunks]  # deterministic


@pytest.mark.anyio
async def test_other_org_and_other_team_cannot_read_chunks(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], uploads: list[Any]
) -> None:
    from core.db import create_pool, user_connection

    owner = sign_up("Chunk Owner")
    intruder = sign_up("Chunk Intruder")
    org = admin_db.execute("select org_id from public.profiles where id = %s", (owner.user_id,)).fetchone()
    assert org is not None
    team_x = admin_db.execute(
        "insert into public.teams (org_id, name) values (%s, 'Team X') returning id", (org["org_id"],)
    ).fetchone()
    assert team_x is not None
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team_x["id"], owner.user_id))
    doc = upload(client, owner, team_x["id"], "rules.docx", make_rules_docx()).json()
    uploads.append((owner, doc["id"]))
    assert client.get(f"/documents/{doc['id']}/chunks", headers=auth(owner)).status_code == 200

    # Other organization: the API says "not found".
    assert client.get(f"/documents/{doc['id']}/chunks", headers=auth(intruder)).status_code == 404

    # Same organization, but no longer in Team X: API 404, and RLS hides the rows in SQL too.
    admin_db.execute("delete from public.team_members where team_id = %s and user_id = %s", (team_x["id"], owner.user_id))
    assert client.get(f"/documents/{doc['id']}/chunks", headers=auth(owner)).status_code == 404
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        async with user_connection(pool, owner.claims) as conn:
            hidden = await (await conn.execute("select count(*) as n from public.chunks where document_id = %s", (doc["id"],))).fetchone()
        assert hidden is not None and hidden["n"] == 0
    finally:
        await pool.close()
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team_x["id"], owner.user_id))
