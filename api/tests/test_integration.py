"""Integration tests against the local Supabase stack.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

from collections.abc import AsyncIterator, Callable
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from core.db import DbPool, create_pool, user_connection
from tests.conftest import SignedUpUser

pytestmark = pytest.mark.integration

SignUp = Callable[[str], SignedUpUser]


@pytest.fixture
async def pool() -> AsyncIterator[DbPool]:
    db_pool = create_pool(get_settings().database_url)
    await db_pool.open(wait=True)
    yield db_pool
    await db_pool.close()


def org_id_of(admin_db: psycopg.Connection[DictRow], user: SignedUpUser) -> UUID:
    row = admin_db.execute("select org_id from public.profiles where id = %s", (user.user_id,)).fetchone()
    assert row is not None
    org_id: UUID = row["org_id"]
    return org_id


def create_document(admin_db: psycopg.Connection[DictRow], org_id: UUID, team_name: str) -> UUID:
    """Insert a document as superuser, creating the team if needed."""
    team = admin_db.execute(
        """
        insert into public.teams (org_id, name) values (%s, %s)
        on conflict (org_id, name) do update set name = excluded.name
        returning id
        """,
        (org_id, team_name),
    ).fetchone()
    assert team is not None
    doc = admin_db.execute(
        "insert into public.documents (org_id, team_id, title) values (%s, %s, %s) returning id",
        (org_id, team["id"], f"{team_name} doc"),
    ).fetchone()
    assert doc is not None
    doc_id: UUID = doc["id"]
    return doc_id


def test_signup_creates_org_team_profile_and_membership(
    sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Acme Corp")

    row = admin_db.execute(
        """
        select o.name as org_name, p.full_name, p.role, t.name as team_name
        from public.profiles p
        join public.organizations o on o.id = p.org_id
        join public.team_members tm on tm.user_id = p.id
        join public.teams t on t.id = tm.team_id and t.org_id = o.id
        where p.id = %s
        """,
        (user.user_id,),
    ).fetchall()

    assert row == [
        {"org_name": "Acme Corp", "full_name": user.full_name, "role": "admin", "team_name": "General"}
    ]


@pytest.mark.anyio
async def test_rls_hides_other_companies(
    sign_up: SignUp, admin_db: psycopg.Connection[DictRow], pool: DbPool
) -> None:
    user_a = sign_up("Company A")
    user_b = sign_up("Company B")
    org_b = org_id_of(admin_db, user_b)
    create_document(admin_db, org_b, "General")

    async with user_connection(pool, user_a.claims) as conn:
        orgs = await (await conn.execute("select name from public.organizations")).fetchall()
        teams_b = await (
            await conn.execute("select id from public.teams where org_id = %s", (org_b,))
        ).fetchall()
        docs_b = await (
            await conn.execute("select id from public.documents where org_id = %s", (org_b,))
        ).fetchall()
        profiles = await (await conn.execute("select id from public.profiles")).fetchall()

    assert orgs == [{"name": "Company A"}]
    assert teams_b == []
    assert docs_b == []
    assert profiles == [{"id": user_a.user_id}]


@pytest.mark.anyio
async def test_rls_hides_documents_of_teams_you_are_not_in(
    sign_up: SignUp, admin_db: psycopg.Connection[DictRow], pool: DbPool
) -> None:
    user = sign_up("Company C")
    org_id = org_id_of(admin_db, user)
    general_doc = create_document(admin_db, org_id, "General")  # user is a member
    secret_doc = create_document(admin_db, org_id, "Team X")  # user is NOT a member

    async with user_connection(pool, user.claims) as conn:
        docs = await (await conn.execute("select id from public.documents")).fetchall()
        teams = await (await conn.execute("select name from public.teams order by name")).fetchall()

    visible = {d["id"] for d in docs}
    assert general_doc in visible
    assert secret_doc not in visible
    # The team itself is visible (same company), only its documents are hidden.
    assert teams == [{"name": "General"}, {"name": "Team X"}]


def test_get_me_returns_real_user_data(sign_up: SignUp) -> None:
    user = sign_up("Me Test Inc")

    with TestClient(app) as client:  # `with` runs the lifespan, opening the DB pool
        response = client.get("/me", headers={"Authorization": f"Bearer {user.access_token}"})

    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == str(user.user_id)
    assert body["email"] == user.email
    assert body["full_name"] == user.full_name
    assert body["role"] == "admin"
    assert body["organization"]["name"] == "Me Test Inc"
    assert [t["name"] for t in body["teams"]] == ["General"]


def test_get_me_without_token_is_401() -> None:
    with TestClient(app) as client:
        response = client.get("/me")

    assert response.status_code == 401
