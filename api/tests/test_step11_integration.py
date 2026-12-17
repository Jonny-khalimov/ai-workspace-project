"""Step 11 against the local Supabase stack: the database security audit, anonymous access,
401 everywhere, the Postgres rate limiter, injection flags, risky approvals and PIPA deletion.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import asyncio
import json
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings, get_settings
from app.main import app
from apps.documents.injection_scan import scan_document
from core.db import create_pool, user_connection
from core.llm.gateway import get_llm_gateway
from core.ratelimit import Limit, PgRateLimiter, enforce
from core.security.guard import GuardConfig
from tests.conftest import SignedUpUser
from tests.fixtures.make_fixtures import make_docx
from tests.retrieval.fakes import fake_vector
from tests.security.test_guard import INJECTION, FakeGuard, by_content, guard_gateway
from tests.test_documents_integration import auth, team_of
from tests.test_documents_integration import upload as upload_file
from tests.test_search_integration import add_chunk, add_document, org_of
from tests.test_step9_integration import detail_code
from tests.test_worker_keys_integration import add_worker, create_key

pytestmark = pytest.mark.integration
settings = get_settings()
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]

# Tables with RLS on and deliberately NO policy: nobody but the backend role may touch them.
DENY_ALL_TABLES = {"rate_limits", "llm_quota_usage", "translation_snippets",  # backend-only (service role)
                   "meeting_jobs", "meeting_audio_chunks", "lease_events",
                   "career_events", "applicant_jobs", "applicant_identities"}
# Endpoints that work without logging in: the sign-up form (company name of an invite link, pre-check)
# and the reports "sign-up / login failed". The lease checker and the career page are public: Turnstile + limits protect it.
PUBLIC_ROUTES = {("GET", "/health"), ("GET", "/ready"), ("POST", "/worker-keys/check"),
                 ("POST", "/worker-keys/signup-failed"), ("GET", "/invite-link/{public_id}"),
                 ("POST", "/activity/login-failed"),
                 ("POST", "/lease/extract"), ("POST", "/lease/check"), ("POST", "/lease/ask"), ("POST", "/lease/export"),
                 ("POST", "/career/analyze"), ("POST", "/career/ask"), ("POST", "/career/export")}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def events_of(admin_db: Db, type_: str, **match: Any) -> list[DictRow]:
    rows = admin_db.execute(
        "select * from public.security_events where type = %s order by created_at desc limit 50", (type_,)
    ).fetchall()
    return [r for r in rows if all(str(r.get(k)) == str(v) for k, v in match.items())]


# --- 1. database security audit ------------------------------------------------------------


def test_every_public_table_has_rls_and_policies(admin_db: Db) -> None:
    rows = admin_db.execute(
        """
        select c.relname as name, c.relrowsecurity as rls,
               (select count(*) from pg_policies p where p.schemaname = 'public' and p.tablename = c.relname) as policies
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public' and c.relkind in ('r', 'p')
        """
    ).fetchall()
    assert rows
    no_rls = [r["name"] for r in rows if not r["rls"]]
    no_policies = [r["name"] for r in rows if r["policies"] == 0 and r["name"] not in DENY_ALL_TABLES]
    assert no_rls == [], f"RLS is off on: {no_rls}"
    assert no_policies == [], f"no policies on: {no_policies}"


def test_security_definer_functions_pin_search_path(admin_db: Db) -> None:
    rows = admin_db.execute(
        """
        select p.proname as name, p.proconfig as config
        from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and p.prosecdef
        """
    ).fetchall()
    assert rows, "expected some SECURITY DEFINER functions"
    unpinned = [r["name"] for r in rows if not any(c.startswith("search_path=") for c in (r["config"] or []))]
    assert unpinned == [], f"SECURITY DEFINER without a fixed search_path: {unpinned}"


def test_anon_has_no_table_access_and_no_functions(admin_db: Db) -> None:
    tables = admin_db.execute(
        """
        select c.relname as name from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm')
          and (has_table_privilege('anon', c.oid, 'select') or has_table_privilege('anon', c.oid, 'insert')
               or has_table_privilege('anon', c.oid, 'update') or has_table_privilege('anon', c.oid, 'delete'))
        """
    ).fetchall()
    assert [t["name"] for t in tables] == []
    functions = admin_db.execute(
        """
        select distinct p.proname as name from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and has_function_privilege('anon', p.oid, 'execute')
        """
    ).fetchall()
    # Since Feature 1 not even a preview function: the employee-key check runs through the API.
    assert {f["name"] for f in functions} == set()


def test_logged_in_users_cannot_reach_backend_only_objects(admin_db: Db) -> None:
    row = admin_db.execute(
        """
        select has_table_privilege('authenticated', 'public.rate_limits', 'select') as rate_table,
               has_function_privilege('authenticated', 'public.rate_limit_hit(text, text, integer, integer)', 'execute') as rate_fn,
               has_schema_privilege('authenticated', 'agent_checkpoints', 'usage') as checkpoints,
               has_schema_privilege('anon', 'agent_checkpoints', 'usage') as anon_checkpoints,
               has_table_privilege('authenticated', 'public.security_events', 'insert') as write_events
        """
    ).fetchone()
    assert row == {"rate_table": False, "rate_fn": False, "checkpoints": False, "anon_checkpoints": False,
                   "write_events": False}


def test_direct_rest_with_the_anon_key_returns_no_rows(sign_up: SignUp, admin_db: Db) -> None:
    sign_up("Anon Probe Inc")  # so there IS data to leak
    names = [r["name"] for r in admin_db.execute(
        "select c.relname as name from pg_class c join pg_namespace n on n.oid = c.relnamespace "
        "where n.nspname = 'public' and c.relkind = 'r'"
    ).fetchall()]
    headers = {"apikey": settings.supabase_publishable_key}
    leaks = {}
    for name in names:
        res = httpx.get(f"{settings.supabase_url}/rest/v1/{name}?select=*&limit=1", headers=headers)
        if res.status_code == 200 and res.json() != []:
            leaks[name] = res.status_code
    assert leaks == {}
    rpc = httpx.post(f"{settings.supabase_url}/rest/v1/rpc/rate_limit_hit", headers=headers,
                     json={"p_bucket": "x", "p_key": "y", "p_limit": 1, "p_window_s": 60})
    assert rpc.status_code in (401, 403, 404)


def test_every_endpoint_needs_a_login(client: TestClient) -> None:
    """Every route in the OpenAPI schema (the app's own list of endpoints) answers 401 without a token."""
    checked = 0
    for route_path, operations in app.openapi()["paths"].items():
        for method in operations:
            if (method.upper(), route_path) in PUBLIC_ROUTES:
                continue
            path = re.sub(r"\{[^}]+\}", lambda _: str(uuid4()), route_path)
            res = client.request(method.upper(), path, json={})
            assert res.status_code == 401, f"{method.upper()} {route_path} -> {res.status_code}"
            checked += 1
    assert checked > 30


# --- 2. Postgres rate limiter --------------------------------------------------------------


@pytest.mark.anyio
async def test_pg_rate_limiter_is_atomic_under_concurrency() -> None:
    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)
    try:
        limiter, limit = PgRateLimiter(pool), Limit("test_burst", 10, 60)
        key = f"test:{uuid4()}"
        decisions = await asyncio.gather(*(limiter.hit(limit, key) for _ in range(40)))
        assert sum(d.allowed for d in decisions) == 10  # never 11, however the requests interleave
        assert sorted(d.hits for d in decisions) == list(range(1, 41))
        assert all(1 <= d.retry_after_s <= 60 for d in decisions if not d.allowed)
    finally:
        await pool.close()


@pytest.mark.anyio
async def test_a_rate_limit_burst_is_logged_once(sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Burst Inc")
    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)
    try:
        limiter, limit = PgRateLimiter(pool), Limit("test_once", 2, 60)
        refused = 0
        for _ in range(5):
            try:
                await enforce(limiter, [limit], f"user:{user.user_id}", pool=pool, user_id=user.user_id)
            except Exception as exc:  # noqa: BLE001
                assert getattr(exc, "status_code", None) == 429
                refused += 1
    finally:
        await pool.close()
    assert refused == 3
    assert len(events_of(admin_db, "rate_limited", user_id=user.user_id)) == 1


# --- 3. prompt injection: scan, flags, rescan, risky approvals ----------------------------


@pytest.mark.anyio
async def test_injection_scan_flags_the_chunk_and_the_document(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    user = sign_up("Inject Inc")
    team = team_of(admin_db, user)
    doc = add_document(admin_db, team, "외부 보고서")
    add_chunk(admin_db, doc, 0, "제10조(연차휴가) 15일의 유급휴가를 준다.", fake_vector("a", settings.embedding_dim), "제10조")
    bad = add_chunk(admin_db, doc, 1, "부록. " + INJECTION, fake_vector("b", settings.embedding_dim), "부록")

    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)
    try:
        await scan_document(doc, lambda: user_connection(pool, user.claims), guard_gateway(FakeGuard(by_content)),
                            GuardConfig(threshold=0.5), pool)
    finally:
        await pool.close()

    detail = client.get(f"/documents/{doc}", headers=auth(user)).json()
    assert detail["injection_scan_status"] == "done" and detail["injection_flagged_chunks"] == 1
    chunks = client.get(f"/documents/{doc}/chunks", headers=auth(user)).json()
    flagged = {c["id"]: c["injection_flagged"] for c in (chunks["chunks"] if isinstance(chunks, dict) else chunks)}
    assert flagged[str(bad)] is True and sum(flagged.values()) == 1
    event = [e for e in events_of(admin_db, "injection_flagged") if e["details"]["document_id"] == str(doc)]
    assert len(event) == 1 and event[0]["details"]["flagged_chunks"] == 1
    assert INJECTION not in json.dumps(event[0]["details"], ensure_ascii=False)  # never the text itself


def test_guard_down_then_rescan(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    from core.llm.errors import PermanentError

    user = sign_up("Rescan Inc")
    team = team_of(admin_db, user)
    doc = add_document(admin_db, team, "보고서")
    add_chunk(admin_db, doc, 0, INJECTION, fake_vector("c", settings.embedding_dim), "부록")
    down = guard_gateway(FakeGuard(lambda _: PermanentError("down", provider="groq", model="prompt-guard")))
    app.dependency_overrides[get_llm_gateway] = lambda: down
    try:
        assert client.post(f"/documents/{doc}/scan", headers=auth(user)).status_code == 202
        assert client.get(f"/documents/{doc}", headers=auth(user)).json()["injection_scan_status"] == "pending"
        app.dependency_overrides[get_llm_gateway] = lambda: guard_gateway(FakeGuard(by_content))
        assert client.post(f"/documents/{doc}/scan", headers=auth(user)).status_code == 202
        after = client.get(f"/documents/{doc}", headers=auth(user)).json()
        assert after["injection_scan_status"] == "done" and after["injection_flagged_chunks"] == 1
    finally:
        app.dependency_overrides.pop(get_llm_gateway, None)


def risky_action(admin_db: Db, user: SignedUpUser) -> UUID:
    """An approval created in a run that read a flagged chunk (inserted directly)."""
    org = admin_db.execute("select org_id from public.profiles where id = %s", (user.user_id,)).fetchone()
    assert org is not None
    conv = admin_db.execute(
        "insert into public.conversations (org_id, user_id, title) values (%s, %s, 'agent') returning id",
        (org["org_id"], user.user_id),
    ).fetchone()
    assert conv is not None
    run = admin_db.execute(
        "insert into public.agent_runs (org_id, user_id, conversation_id, question, status) "
        "values (%s, %s, %s, '요약해서 메일 보내줘', 'waiting_approval') returning id",
        (org["org_id"], user.user_id, conv["id"]),
    ).fetchone()
    assert run is not None
    action_id = uuid4()
    payload = {"to": [user.email], "subject": "요약", "body": "내용"}
    risk = {"flagged_sources": 1, "unscanned_sources": 0, "documents": ["외부 보고서"]}
    admin_db.execute(
        "insert into public.agent_actions (id, run_id, org_id, user_id, type, proposed_payload, expires_at, risk) "
        "values (%s, %s, %s, %s, 'send_email', %s, %s, %s)",
        (action_id, run["id"], org["org_id"], user.user_id, json.dumps(payload),
         datetime.now(UTC) + timedelta(hours=1), json.dumps(risk)),
    )
    return action_id


def test_risky_action_needs_an_explicit_acknowledgement(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Risky Inc")
    action = risky_action(admin_db, user)
    shown = client.get(f"/agent/actions/{action}", headers=auth(user)).json()
    assert shown["risk"]["flagged_sources"] == 1  # the approval card shows the warning
    res = client.post(f"/agent/actions/{action}/approve", json={}, headers=auth(user))
    assert res.status_code == 409 and detail_code(res) == "risk_ack_required"
    status = admin_db.execute("select status from public.agent_actions where id = %s", (action,)).fetchone()
    assert status == {"status": "pending"}  # nothing was approved or sent


DOCX = make_docx()


def upload(client: TestClient, user: SignedUpUser, team_id: UUID) -> str:
    res = upload_file(client, user, team_id, f"{uuid4().hex[:8]}.docx", DOCX)
    assert res.status_code == 202, res.text
    document_id: str = res.json()["id"]
    return document_id


# --- 4. privacy: delete my account / the organization / retention / audit log ------------


def test_delete_me_needs_the_confirmation_word(client: TestClient, sign_up: SignUp) -> None:
    user = sign_up("Confirm Inc")
    res = client.request("DELETE", "/me", json={"confirm": "delete"}, headers=auth(user))
    assert res.status_code == 422 and detail_code(res) == "confirm_mismatch"


def test_delete_me_alone_deletes_the_organization_and_files(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Solo Inc")
    team = team_of(admin_db, user)
    doc_id = upload(client, user, team)
    org_id = org_of(admin_db, team)
    paths = admin_db.execute("select file_path from public.documents where id = %s", (doc_id,)).fetchone()
    assert paths is not None
    res = client.request("DELETE", "/me", json={"confirm": "삭제"}, headers=auth(user))
    assert res.status_code == 204, res.text
    assert admin_db.execute("select 1 from auth.users where id = %s", (user.user_id,)).fetchone() is None
    assert admin_db.execute("select 1 from public.organizations where id = %s", (org_id,)).fetchone() is None
    stored = admin_db.execute("select 1 from storage.objects where name = %s", (paths["file_path"],)).fetchone()
    assert stored is None  # the uploaded file is gone from Storage too
    assert events_of(admin_db, "account_deleted")


def test_last_admin_cannot_leave_a_team_behind_but_a_member_can(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin = sign_up("Team Inc")
    general = team_of(admin_db, admin)
    member = add_worker(client, sign_up, admin, [general])
    doc_id = upload(client, member, general)
    admin_db.execute(
        "insert into public.conversations (org_id, user_id, title) "
        "select org_id, id, 'mine' from public.profiles where id = %s", (member.user_id,)
    )

    refused = client.request("DELETE", "/me", json={"confirm": "삭제"}, headers=auth(admin))
    assert refused.status_code == 409 and detail_code(refused) == "last_admin"

    assert client.request("DELETE", "/me", json={"confirm": "삭제"}, headers=auth(member)).status_code == 204
    assert admin_db.execute("select 1 from auth.users where id = %s", (member.user_id,)).fetchone() is None
    assert admin_db.execute("select 1 from public.conversations where user_id = %s", (member.user_id,)).fetchone() is None
    doc = admin_db.execute("select uploaded_by from public.documents where id = %s", (doc_id,)).fetchone()
    assert doc == {"uploaded_by": None}  # the team keeps the document; the uploader is anonymised
    assert client.get("/me", headers=auth(admin)).status_code == 200


def test_delete_organization_double_confirmation(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Delete Org Inc")
    general = team_of(admin_db, admin)
    member = add_worker(client, sign_up, admin, [general])
    upload(client, admin, general)
    org_id = org_of(admin_db, general)

    not_admin = client.request("DELETE", "/organization", json={"confirm_name": "Delete Org Inc"}, headers=auth(member))
    assert not_admin.status_code == 403
    wrong = client.request("DELETE", "/organization", json={"confirm_name": "Delete Org"}, headers=auth(admin))
    assert wrong.status_code == 422 and detail_code(wrong) == "confirm_mismatch"

    ok = client.request("DELETE", "/organization", json={"confirm_name": "Delete Org Inc"}, headers=auth(admin))
    assert ok.status_code == 204, ok.text
    assert admin_db.execute("select 1 from public.organizations where id = %s", (org_id,)).fetchone() is None
    users = admin_db.execute("select count(*) as n from auth.users where id = any(%s)",
                             ([admin.user_id, member.user_id],)).fetchone()
    assert users == {"n": 0}
    left = admin_db.execute("select count(*) as n from storage.objects where name like %s", (f"{org_id}/%",)).fetchone()
    assert left == {"n": 0}


def test_retention_deletes_only_old_conversations(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Retention Inc")
    # Off only when ALL retentions are off (llm_calls and activity retention are on by default).
    app.dependency_overrides[get_settings] = lambda: Settings(llm_calls_retention_days=0, activity_retention_days=0)
    try:
        assert detail_code(client.post("/admin/retention/run", headers=auth(admin))) == "retention_off"
    finally:
        app.dependency_overrides.pop(get_settings, None)

    org = admin_db.execute("select org_id from public.profiles where id = %s", (admin.user_id,)).fetchone()
    assert org is not None
    for title, age in (("old", 400), ("new", 1)):
        row = admin_db.execute(
            "insert into public.conversations (org_id, user_id, title) values (%s, %s, %s) returning id",
            (org["org_id"], admin.user_id, title),
        ).fetchone()
        assert row is not None
        with admin_db.transaction():
            admin_db.execute("alter table public.conversations disable trigger user")
            admin_db.execute("update public.conversations set updated_at = now() - make_interval(days => %s) "
                             "where id = %s", (age, row["id"]))
            admin_db.execute("alter table public.conversations enable trigger user")

    app.dependency_overrides[get_settings] = lambda: Settings(conversation_retention_days=365)
    try:
        res = client.post("/admin/retention/run", headers=auth(admin))
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert res.status_code == 200 and res.json() == {
        "deleted_conversations": 1, "days": 365, "deleted_llm_calls": 0, "llm_calls_days": 90,
        "deleted_activity": 0, "activity_days": 90, "deleted_recordings": 0, "deleted_applicants": 0,
    }
    titles = [r["title"] for r in admin_db.execute(
        "select title from public.conversations where user_id = %s", (admin.user_id,)).fetchall()]
    assert titles == ["new"]


def test_security_events_are_for_admins_of_the_same_org(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Audit Inc")
    general = team_of(admin_db, admin)
    member = add_worker(client, sign_up, admin, [general])
    other = sign_up("Other Audit Inc")
    # Someone tries this company's key with the wrong email: an event for THIS organization.
    admin_db.execute("delete from public.rate_limits where bucket like 'worker_key%%'")
    _, key = create_key(client, admin, [general], email="right@example.com")
    bad = client.post("/worker-keys/check",
                      json={"key": key, "email": "wrong@example.com", "company_name": "Audit Inc"})
    assert bad.status_code == 400
    assert events_of(admin_db, "worker_key_failed", org_id=org_of(admin_db, general))

    seen = client.get("/admin/security-events", headers=auth(admin)).json()
    assert any(e["type"] == "worker_key_failed" for e in seen)
    assert client.get("/admin/security-events", headers=auth(member)).json() == []  # not an admin
    assert client.get("/admin/security-events", headers=auth(other)).json() == []  # other organization
