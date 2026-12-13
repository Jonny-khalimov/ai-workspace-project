"""Feature 1 against the local Supabase stack: employee keys and the two kinds of sign-up.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import json
import re
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings, get_settings
from app.main import app
from app.worker_keys import key_hash, new_key, normalize_company_name
from tests.conftest import FakeMailbox, SignedUpUser, auth_signup
from tests.test_documents_integration import auth, team_of
from tests.test_search_integration import org_of

pytestmark = pytest.mark.integration
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]
INVALID = {"detail": {"code": "worker_key_invalid", "message": "The key, email or company name is incorrect."}}


@pytest.fixture
def client(admin_db: Db) -> Iterator[TestClient]:
    # Every TestClient request comes from the same "IP": start each test with empty key buckets.
    admin_db.execute("delete from public.rate_limits where key like 'ip:%%' or key like 'prefix:%%'")
    with TestClient(app) as test_client:
        yield test_client


def new_email() -> str:
    return f"test-{uuid4().hex[:12]}@example.com"


def create_key(
    client: TestClient, admin: SignedUpUser, team_ids: list[UUID], *, email: str, role: str = "member",
    full_name: str = "김직원",
) -> tuple[str, str]:
    """Returns (key id, the key itself, read from the email the worker gets)."""
    mailbox = app.state.email_sender = FakeMailbox()
    res = client.post("/worker-keys", headers=auth(admin), json={
        "full_name": full_name, "email": email, "role": role, "team_ids": [str(t) for t in team_ids],
    })
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["secret"] is None and body["key"]["email_status"] == "sent"  # the admin never sees the key
    return body["key"]["id"], key_from(mailbox, email)


KEY_IN_MAIL = re.compile(r"직원 가입 키: ([A-Z2-9]{3}-[A-Z2-9]{4}-[A-Z2-9]{4})")


def key_from(mailbox: FakeMailbox, email: str) -> str:
    """The key in the newest mail, which must have gone to exactly this address."""
    mail = mailbox.sent[-1]
    assert mail.to == [email.lower()]
    found = KEY_IN_MAIL.search(mail.body)
    assert found is not None
    # No URL in the mail holds the key.
    assert not any(found.group(1) in url for url in re.findall(r"https?://\S+", mail.body))
    return found.group(1)


def add_worker(client: TestClient, sign_up: SignUp, admin: SignedUpUser, team_ids: list[UUID],
               role: str = "member") -> SignedUpUser:
    """A second person in the admin's organization, the real way: key + "Join as an employee"."""
    email = new_email()
    _, secret = create_key(client, admin, team_ids, email=email, role=role)
    return sign_up(admin.company_name, worker_key=secret, email=email)


def org_count(admin_db: Db) -> int:
    row = admin_db.execute("select count(*) as n from public.organizations").fetchone()
    assert row is not None
    return int(row["n"])


def key_status(client: TestClient, admin: SignedUpUser, key_id: str) -> str:
    return {k["id"]: k["status"] for k in client.get("/worker-keys", headers=auth(admin)).json()}[key_id]


def as_role(admin_db: Db, role: str, claims: dict[str, Any], sql: str, params: tuple[Any, ...] = ()) -> list[DictRow]:
    with admin_db.transaction():
        admin_db.execute(f"set local role {role}")
        admin_db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims),))
        cur = admin_db.execute(sql, params)
        return cur.fetchall() if cur.description else []


# --- Python and SQL agree --------------------------------------------------------------------


def test_python_and_sql_agree_on_hashes_and_company_names(admin_db: Db) -> None:
    key = new_key()
    for typed in (key, key.lower(), key.replace("-", ""), f" {key} ", "not-a-key"):
        row = admin_db.execute("select public.worker_key_hash(%s) as h", (typed,)).fetchone()
        assert row is not None and row["h"] == key_hash(typed)
    for name in ("(주) 에이아이  워크스페이스", "㈜Acme　Corp", "에이아이 주식회사", "（주）Ｘ", "Plain"):
        row = admin_db.execute("select public.normalize_company_name(%s) as n", (name,)).fetchone()
        assert row is not None and row["n"] == normalize_company_name(name), name


# --- the happy path --------------------------------------------------------------------------


def test_correct_key_joins_the_right_org_teams_and_role(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("(주)키 테스트 컴퍼니")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    sales = client.post("/teams", json={"name": "영업팀"}, headers=auth(admin)).json()["id"]

    key_id, secret = create_key(client, admin, [UUID(sales)], email="Kim.Worker." + new_email(), role="admin")
    stored = admin_db.execute("select * from public.worker_keys where id = %s", (key_id,)).fetchone()
    assert stored is not None
    assert secret not in json.dumps(stored, default=str) and stored["key_hash"] == key_hash(secret)  # hash only
    assert stored["email"] == stored["email"].lower()
    assert key_status(client, admin, key_id) == "unused"

    # The pre-check forgives case, dashes and the company-form markers / spaces.
    email = stored["email"]
    typed_key = secret.lower().replace("-", "")
    res = client.post("/worker-keys/check", json={"key": typed_key, "email": email.upper(), "company_name": "키테스트컴퍼니 주식회사"})
    assert res.status_code == 204, res.text
    assert key_status(client, admin, key_id) == "unused"  # checking does not use the key

    before = org_count(admin_db)
    worker = sign_up("키 테스트 컴퍼니 주식회사", worker_key=typed_key, email=email.upper())
    assert org_count(admin_db) == before  # a worker NEVER creates an organization

    profile = admin_db.execute("select org_id, role, full_name from public.profiles where id = %s", (worker.user_id,)).fetchone()
    assert profile == {"org_id": org, "role": "admin", "full_name": worker.full_name}
    teams = admin_db.execute("select team_id from public.team_members where user_id = %s", (worker.user_id,)).fetchall()
    assert [t["team_id"] for t in teams] == [UUID(sales)]
    meta = admin_db.execute("select raw_user_meta_data from auth.users where id = %s", (worker.user_id,)).fetchone()
    assert meta is not None and "worker_key" not in meta["raw_user_meta_data"]  # not in the JWT

    me = client.get("/me", headers=auth(worker)).json()
    assert me["organization"]["id"] == str(org) and [t["name"] for t in me["teams"]] == ["영업팀"]
    listed = {k["id"]: k for k in client.get("/worker-keys", headers=auth(admin)).json()}[key_id]
    assert listed["status"] == "used" and listed["used_by_name"] == worker.full_name and listed["used_at"]

    # Single use: the same key (even with the same email) can't make a second account.
    again = auth_signup(new_email(), {"signup_type": "worker", "worker_key": secret, "company_name": admin.company_name})
    assert again.status_code >= 400


def test_default_role_is_member_and_deleted_teams_fall_back_to_general(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin = sign_up("Fallback Corp")
    general = team_of(admin_db, admin)
    temp = client.post("/teams", json={"name": "Temp"}, headers=auth(admin)).json()["id"]
    email = new_email()
    _, secret = create_key(client, admin, [UUID(temp)], email=email)
    assert client.delete(f"/teams/{temp}", headers=auth(admin)).status_code == 204
    worker = sign_up("Fallback Corp", worker_key=secret, email=email)
    profile = admin_db.execute("select role from public.profiles where id = %s", (worker.user_id,)).fetchone()
    assert profile == {"role": "member"}
    teams = admin_db.execute("select team_id from public.team_members where user_id = %s", (worker.user_id,)).fetchall()
    assert [t["team_id"] for t in teams] == [general]


# --- every failure looks the same ------------------------------------------------------------


def test_every_mismatch_fails_with_the_same_generic_error(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Generic Error Corp")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    company = admin.company_name

    good_email = new_email()
    good_id, good = create_key(client, admin, [general], email=good_email)
    expired_email = new_email()
    expired_id, expired = create_key(client, admin, [general], email=expired_email)
    admin_db.execute("update public.worker_keys set expires_at = now() - interval '1 minute' where id = %s", (expired_id,))
    revoked_email = new_email()
    revoked_id, revoked = create_key(client, admin, [general], email=revoked_email)
    assert client.delete(f"/worker-keys/{revoked_id}", headers=auth(admin)).status_code == 204
    used_email = new_email()
    _, used = create_key(client, admin, [general], email=used_email)
    sign_up(company, worker_key=used, email=used_email)

    cases = {
        "email": (good, new_email(), company),
        "company": (good, good_email, "Other Company"),
        "expired": (expired, expired_email, company),
        "used": (used, used_email, company),
        "revoked": (revoked, revoked_email, company),
        "unknown": (new_key(), good_email, company),
        "format": ("NOT-A-KEY", good_email, company),
    }
    orgs_before = org_count(admin_db)
    auth_bodies = []
    for reason, (key, email, company_name) in cases.items():
        # 1. The pre-check: 400 and exactly the same body, whatever is wrong.
        res = client.post("/worker-keys/check", json={"key": key, "email": email, "company_name": company_name})
        assert (res.status_code, res.json()) == (400, INVALID), reason
        # 2. Skipping the form and calling Supabase Auth directly: the trigger refuses it too.
        direct = auth_signup(new_email() if reason == "used" else email,
                             {"signup_type": "worker", "worker_key": key, "company_name": company_name})
        assert direct.status_code >= 400, reason
        auth_bodies.append(direct.json())
    assert all(body == auth_bodies[0] for body in auth_bodies)  # nothing tells the reasons apart

    # A key typed into the COMPANY form: refused the same way (and no company is created).
    on_company_form = auth_signup(good_email, {"signup_type": "company", "company_name": company, "worker_key": good})
    assert on_company_form.status_code >= 400 and on_company_form.json() == auth_bodies[0]
    no_type = auth_signup(good_email, {"company_name": company, "worker_key": good})
    assert no_type.status_code >= 400 and no_type.json() == auth_bodies[0]
    # The old invite flow is gone: a leftover token doesn't silently create a company.
    legacy = auth_signup(new_email(), {"company_name": "Legacy", "invite_token": "x" * 43})
    assert legacy.status_code >= 400

    assert org_count(admin_db) == orgs_before
    leaked = admin_db.execute("select count(*) as n from auth.users where email = any(%s)",
                              ([good_email, expired_email, revoked_email],)).fetchone()
    assert leaked == {"n": 0}  # no account was created by any failed attempt
    assert key_status(client, admin, good_id) == "unused"  # failed attempts don't burn the key

    # The real reasons are in the security log, for this organization's admins.
    rows = admin_db.execute(
        "select details from public.security_events where type = 'worker_key_failed' and org_id = %s", (org,)
    ).fetchall()
    reasons = {r["details"]["reason"] for r in rows}
    assert {"email", "company", "expired", "used", "revoked"} <= reasons
    logged = json.dumps([r["details"] for r in rows])
    assert good_email not in logged and expired_email not in logged  # emails are masked in the log
    seen = client.get("/admin/security-events", headers=auth(admin)).json()
    assert any(e["type"] == "worker_key_failed" for e in seen)


def test_the_key_is_never_taken_from_a_url(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    """URLs land in browser history, logs and Referer headers: the key only travels in a POST body."""
    admin = sign_up("Url Corp")
    general = team_of(admin_db, admin)
    email = new_email()
    _, secret = create_key(client, admin, [general], email=email)
    query = {"key": secret, "email": email, "company_name": "Url Corp"}

    # The pre-check ignores the query string: without a body it is refused, never looked up.
    res = client.post("/worker-keys/check", params=query)
    assert res.status_code == 422
    assert client.post("/worker-keys/check", params=query, json={**query, "key": new_key()}).json() == INVALID
    assert client.post("/worker-keys/check", json=query).status_code == 204  # the body is what counts

    # The old invite-link lookup is gone (API and database).
    assert client.post("/worker-keys/preview", json={"key": secret}).status_code in (404, 405)
    assert client.get("/worker-keys/preview", params={"key": secret}).status_code in (404, 405)
    gone = admin_db.execute("select to_regprocedure('public.worker_key_preview(text)') as fn").fetchone()
    assert gone == {"fn": None}


# --- who can manage keys ---------------------------------------------------------------------


def test_members_cannot_create_or_see_keys(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Member Rules Corp")
    general = team_of(admin_db, admin)
    org = org_of(admin_db, general)
    key_id, _ = create_key(client, admin, [general], email=new_email())
    member = add_worker(client, sign_up, admin, [general])

    res = client.post("/worker-keys", headers=auth(member),
                      json={"full_name": "x", "email": new_email(), "team_ids": [str(general)]})
    assert res.status_code == 403
    assert client.get("/worker-keys", headers=auth(member)).json() == []
    assert client.post(f"/worker-keys/{key_id}/reissue", headers=auth(member)).status_code == 404
    assert client.delete(f"/worker-keys/{key_id}", headers=auth(member)).status_code == 404
    assert key_status(client, admin, key_id) == "unused"

    # Directly in the database (bypassing the API): refused too.
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(admin_db, "authenticated", member.claims,
                "insert into public.worker_keys (org_id, key_hash, full_name, email, team_ids, created_by) "
                "values (%s, %s, 'x', 'x@example.com', %s, %s)", (org, "a" * 64, [general], member.user_id))
    assert as_role(admin_db, "authenticated", member.claims, "select * from public.worker_keys") == []
    # Nobody marks a key used by hand, not even an admin (no column privilege).
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(admin_db, "authenticated", admin.claims,
                "update public.worker_keys set used_at = now() where id = %s", (key_id,))
    # The rule functions are for the backend only: not callable through Supabase's REST API.
    for role, claims in (("authenticated", member.claims), ("anon", {})):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(admin_db, role, claims, "select * from public.worker_key_check('ABC-DEFG-HJKM', 'a@b.co', 'x')")


def test_another_orgs_admin_cannot_see_or_revoke_keys(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, other = sign_up("Owner Corp"), sign_up("Other Corp")
    general = team_of(admin_db, admin)
    key_id, _ = create_key(client, admin, [general], email=new_email())

    assert key_id not in {k["id"] for k in client.get("/worker-keys", headers=auth(other)).json()}
    assert client.delete(f"/worker-keys/{key_id}", headers=auth(other)).status_code == 404
    assert client.post(f"/worker-keys/{key_id}/reissue", headers=auth(other)).status_code == 404
    assert key_status(client, admin, key_id) == "unused"
    # Nor put another company's team into a key.
    res = client.post("/worker-keys", headers=auth(other),
                      json={"full_name": "x", "email": new_email(), "team_ids": [str(general)]})
    assert res.status_code == 403


def test_a_new_key_for_the_same_person_replaces_the_old_one(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Reissue Corp")
    general = team_of(admin_db, admin)
    email = new_email()
    first_id, first = create_key(client, admin, [general], email=email, role="admin")
    second_id, _ = create_key(client, admin, [general], email=email.upper())  # same person, any case
    assert key_status(client, admin, first_id) == "revoked"
    assert key_status(client, admin, second_id) == "unused"

    res = client.post(f"/worker-keys/{second_id}/reissue", headers=auth(admin))
    assert res.status_code == 201
    third = res.json()["key"]
    assert (third["email"], third["role"], third["team_ids"], third["status"]) == (email, "member", [str(general)], "unused")
    assert key_status(client, admin, second_id) == "revoked"

    # The revoked first key can't be used any more; revoking twice is a 404.
    assert client.post("/worker-keys/check", json={"key": first, "email": email, "company_name": "Reissue Corp"}).status_code == 400
    assert client.delete(f"/worker-keys/{first_id}", headers=auth(admin)).status_code == 404
    # Max 7 days, even for the database itself.
    with pytest.raises(psycopg.errors.CheckViolation):
        admin_db.execute("update public.worker_keys set expires_at = created_at + interval '8 days' where id = %s", (first_id,))


# --- rate limits -----------------------------------------------------------------------------


def test_precheck_is_rate_limited_per_ip_and_per_key_prefix(client: TestClient) -> None:
    def check(key: str) -> httpx.Response:
        return client.post("/worker-keys/check", json={"key": key, "email": "a@example.com", "company_name": "x"})

    app.dependency_overrides[get_settings] = lambda: Settings(worker_key_check_rate_limit_per_minute=3)
    try:
        codes = [check(new_key()).status_code for _ in range(4)]
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert codes == [400, 400, 400, 429]

    # Many IPs guessing keys with the same prefix share one budget (simulated: a high per-IP limit).
    app.dependency_overrides[get_settings] = lambda: Settings(
        worker_key_check_rate_limit_per_minute=100, worker_key_prefix_rate_limit_per_hour=2)
    try:
        same_prefix = [check(f"ZZZ-{new_key()[4:]}") for _ in range(3)]
        other_prefix = check(f"YYY-{new_key()[4:]}")
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert [r.status_code for r in same_prefix] == [400, 400, 429]
    assert same_prefix[-1].json()["detail"]["limit"] == "worker_key_prefix_hour"
    assert "retry-after" in same_prefix[-1].headers
    assert other_prefix.status_code == 400
