"""Invite links, emailed keys and the admins' activity notifications (needs `supabase start`)."""

import json
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings, get_settings
from app.main import app
from app.worker_keys import new_key
from tests.conftest import FakeMailbox, SignedUpUser, auth_signup
from tests.test_documents_integration import auth, team_of
from tests.test_search_integration import org_of
from tests.test_worker_keys_integration import add_worker, as_role, create_key, key_from, new_email

pytestmark = pytest.mark.integration
settings = get_settings()
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]
TEST_LOGIN = "test-password-123"  # what conftest.auth_signup uses


@pytest.fixture
def client(admin_db: Db) -> Iterator[TestClient]:
    reset_ip_limits(admin_db)
    with TestClient(app) as test_client:
        yield test_client


def reset_ip_limits(admin_db: Db) -> None:
    """Every test request comes from the same "IP"."""
    admin_db.execute("delete from public.rate_limits where key like 'ip:%%' or key like 'prefix:%%'")


def activity(client: TestClient, admin: SignedUpUser, **params: Any) -> list[dict[str, Any]]:
    res = client.get("/activity", headers=auth(admin), params=params)
    assert res.status_code == 200, res.text
    return list(res.json()["items"])


def unread(client: TestClient, admin: SignedUpUser) -> int:
    return int(client.get("/activity/unread", headers=auth(admin)).json()["count"])


def invite_id(client: TestClient, admin: SignedUpUser) -> str:
    url: str = client.get("/invite-link", headers=auth(admin)).json()["url"]
    return url.rpartition("&org=")[2]


def log_in(user: SignedUpUser, password: str = TEST_LOGIN) -> httpx.Response:
    return httpx.post(
        f"{settings.supabase_url}/auth/v1/token?grant_type=password",
        headers={"apikey": settings.supabase_publishable_key, "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) Chrome/140.0 Safari/537"},
        json={"email": user.email, "password": password},
    )


# --- the invite link -------------------------------------------------------------------------


def test_invite_link_gives_the_company_name_and_nothing_else(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("(주)초대 링크")
    org = org_of(admin_db, team_of(admin_db, admin))
    url = client.get("/invite-link", headers=auth(admin)).json()["url"]
    public_id = invite_id(client, admin)
    assert url.endswith(f"/signup?type=employee&org={public_id}")
    assert str(org) not in url and "초대" not in url  # not the UUID, not the company name

    _, key = create_key(client, admin, [team_of(admin_db, admin)], email=new_email())
    res = client.get(f"/invite-link/{public_id}")  # no login
    assert res.json() == {"company_name": "(주)초대 링크"}
    assert key not in res.text

    # Regenerate: the old link stops working, the new one works.
    new_url = client.post("/invite-link/regenerate", headers=auth(admin)).json()["url"]
    assert new_url != url
    assert client.get(f"/invite-link/{public_id}").status_code == 404
    assert client.get(f"/invite-link/{new_url.rpartition('=')[2]}").status_code == 200
    for bad in ("x", str(org), "0" * 20):
        assert client.get(f"/invite-link/{bad}").status_code == 404


def test_members_cannot_read_or_change_the_invite_link(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Invite Rules Corp")
    member = add_worker(client, sign_up, admin, [team_of(admin_db, admin)])
    before = invite_id(client, admin)
    assert client.get("/invite-link", headers=auth(member)).status_code == 403
    assert client.post("/invite-link/regenerate", headers=auth(member)).status_code == 403
    assert as_role(admin_db, "authenticated", member.claims,
                   "update public.organizations set invite_id = default returning id") == []
    assert invite_id(client, admin) == before


# --- the key email ---------------------------------------------------------------------------


def test_adding_a_member_emails_the_key_in_two_languages(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("메일 컴퍼니")
    mailbox = app.state.email_sender = FakeMailbox()
    email = new_email()
    res = client.post("/worker-keys", headers=auth(admin), json={
        "full_name": "김직원", "email": email, "team_ids": [str(team_of(admin_db, admin))]})
    key = key_from(mailbox, email)
    assert key not in res.text  # the admin's answer does not contain it
    assert key not in client.get("/worker-keys", headers=auth(admin)).text
    body = mailbox.sent[0].body
    for text in ("김직원", "메일 컴퍼니", f"&org={invite_id(client, admin)}", "만료:", "Expires:", "무시", "ignore it"):
        assert text in body
    [event] = activity(client, admin, type="key_emailed")
    assert (event["name"], event["actor_name"]) == ("김직원", admin.full_name)
    assert event["email"] == f"{email[0]}***@example.com"  # not a member yet: masked
    assert key not in json.dumps(event)


def test_resend_revokes_the_old_key_and_emails_a_new_one(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Resend Corp")
    email = new_email()
    old_id, old = create_key(client, admin, [team_of(admin_db, admin)], email=email)
    mailbox = app.state.email_sender = FakeMailbox()
    res = client.post(f"/worker-keys/{old_id}/reissue", headers=auth(admin))
    assert res.status_code == 201 and res.json()["secret"] is None
    new = key_from(mailbox, email)
    assert new != old

    def check(key: str) -> int:
        return client.post("/worker-keys/check", json={"key": key, "email": email, "company_name": "Resend Corp"}).status_code

    assert (check(old), check(new)) == (400, 204)
    [revoked] = activity(client, admin, type="key_revoked")
    assert revoked["reason"] == "replaced_by_new_key"
    assert activity(client, admin, type="signup_failed")[0]["reason"] == "key_revoked"


def test_a_failed_email_shows_the_key_once_with_the_reason(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Mail Down Corp")
    for mailbox, reason in (
        (FakeMailbox(fail_with="email_recipient_refused"), "email_recipient_refused"),
        (FakeMailbox(provider="demo"), "email_not_configured"),  # demo only pretends to send
    ):
        app.state.email_sender = mailbox
        email = new_email()
        res = client.post("/worker-keys", headers=auth(admin), json={
            "full_name": "x", "email": email, "team_ids": [str(team_of(admin_db, admin))]}).json()
        assert (res["key"]["email_status"], res["key"]["email_error"]) == ("failed", reason)
        assert client.post("/worker-keys/check", json={
            "key": res["secret"], "email": email, "company_name": "Mail Down Corp"}).status_code == 204
        assert res["secret"] not in client.get("/worker-keys", headers=auth(admin)).text  # only that once
        event = activity(client, admin, type="key_email_failed")[0]
        assert event["reason"] == reason and event["reason_ko"] and event["reason_en"] and event["unread"]


def test_an_address_list_is_not_an_email_address(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Injection Corp")
    for bad in ("a,b@example.com", "a@example.com,b", "<a@example.com>", "a@example.com\nBcc:x"):
        res = client.post("/worker-keys", headers=auth(admin), json={
            "full_name": "x", "email": bad, "team_ids": [str(team_of(admin_db, admin))]})
        assert res.status_code == 422, bad


# --- failed sign-ups: the right reason, for the right organization ---------------------------


def test_each_signup_failure_tells_the_admin_the_exact_reason(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Reasons Corp")
    team = team_of(admin_db, admin)
    company, link = admin.company_name, invite_id(client, admin)

    good_email = new_email()
    _, good = create_key(client, admin, [team], email=good_email)
    expired_email = new_email()
    expired_id, expired = create_key(client, admin, [team], email=expired_email)
    admin_db.execute("update public.worker_keys set expires_at = now() - interval '1 minute' where id = %s", (expired_id,))
    revoked_email = new_email()
    revoked_id, revoked = create_key(client, admin, [team], email=revoked_email)
    client.delete(f"/worker-keys/{revoked_id}", headers=auth(admin))
    used_email = new_email()
    _, used = create_key(client, admin, [team], email=used_email)
    sign_up(company, worker_key=used, email=used_email)

    cases: dict[str, dict[str, str]] = {
        "email_mismatch": {"key": good, "email": new_email(), "company_name": company},
        "company_mismatch": {"key": good, "email": good_email, "company_name": "Wrong"},
        "key_expired": {"key": expired, "email": expired_email, "company_name": company},
        "key_revoked": {"key": revoked, "email": revoked_email, "company_name": company},
        "key_already_used": {"key": used, "email": used_email, "company_name": company},
        # No such key: only the invite link says which company they were trying to join.
        "key_unknown": {"key": new_key(), "email": good_email, "company_name": company, "invite_id": link},
        "key_format": {"key": "nonsense", "email": good_email, "company_name": company, "invite_id": link},
    }
    answers = []
    for reason, body in cases.items():
        reset_ip_limits(admin_db)
        res = client.post("/worker-keys/check", json=body)
        assert res.status_code == 400
        answers.append(res.json())
        event = activity(client, admin, type="signup_failed")[0]
        assert (event["reason"], event["source"], event["failed"], event["unread"]) == (reason, "server", True, True)
        assert event["email"] == f"{body['email'][0]}***@example.com"
    assert all(a == answers[0] for a in answers)  # the worker can't tell the reasons apart

    # Refused by Supabase Auth after the key was fine: the browser reports it, marked as such.
    for code, reason in (("weak_password", "weak_password"), ("email_send_failed", "email_send_failed"),
                         ("over_email_send_rate_limit", "rate_limited"), ("made_up", "unknown")):
        reset_ip_limits(admin_db)
        res = client.post("/worker-keys/signup-failed",
                          json={"key": good, "email": good_email, "company_name": company, "code": code})
        assert res.status_code == 204
        event = activity(client, admin, type="signup_failed")[0]
        assert (event["reason"], event["source"]) == (reason, "client")


def test_a_failure_nobody_owns_is_shown_to_nobody(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    sign_up("Nobody Corp")
    before = admin_db.execute("select count(*) as n from public.activity_events").fetchone()
    email = new_email()
    # Unknown key and no (or a made-up) invite link: naming the company is not enough to reach its admins.
    for extra in ({}, {"invite_id": "0" * 20}):
        client.post("/worker-keys/check", json={"key": new_key(), "email": email, "company_name": "Nobody Corp", **extra})
    # A login with an address that is nobody's member.
    res = client.post("/activity/login-failed", json={"email": email, "code": "invalid_credentials"})
    assert res.status_code == 204 and res.content == b""
    assert admin_db.execute("select count(*) as n from public.activity_events").fetchone() == before
    logged = admin_db.execute(
        "select org_id, details from public.security_events where type = 'login_failed' order by created_at desc limit 1"
    ).fetchone()
    assert logged == {"org_id": None, "details": {"reason": "unknown_email", "email": f"{email[0]}***@example.com"}}


def test_rate_limited_signups_make_one_event(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Limit Corp")
    _, key = create_key(client, admin, [team_of(admin_db, admin)], email=new_email())
    reset_ip_limits(admin_db)
    app.dependency_overrides[get_settings] = lambda: Settings(worker_key_check_rate_limit_per_minute=1)
    try:
        body = {"key": key, "email": new_email(), "company_name": "Limit Corp"}
        codes = [client.post("/worker-keys/check", json=body).status_code for _ in range(4)]
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert codes == [400, 429, 429, 429]
    reasons = [e["reason"] for e in activity(client, admin, type="signup_failed")]
    assert sorted(reasons) == ["email_mismatch", "rate_limited"]


def test_a_flood_of_failures_is_capped_per_organization(client: TestClient, sign_up: SignUp) -> None:
    admin = sign_up("Flood Corp")
    app.dependency_overrides[get_settings] = lambda: Settings(
        activity_failures_per_org_per_hour=2, auth_report_rate_limit_per_minute=100)
    try:
        for _ in range(5):
            client.post("/activity/login-failed", json={"email": admin.email, "code": "invalid_credentials"})
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert len(activity(client, admin, type="login_failed")) == 2


def test_admins_get_an_email_about_failed_signups_only_if_they_want(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin = sign_up("Notify Corp")
    _, key = create_key(client, admin, [team_of(admin_db, admin)], email=new_email())
    mailbox = app.state.email_sender = FakeMailbox()
    body = {"key": key, "email": "secret.person@example.com", "company_name": "Notify Corp"}
    client.post("/worker-keys/check", json=body)
    assert mailbox.sent == []  # off by default
    res = client.patch("/activity/settings", headers=auth(admin), json={"notify_failed_signups": True})
    assert res.json() == client.get("/activity/settings", headers=auth(admin)).json() == {"notify_failed_signups": True}
    client.post("/worker-keys/check", json=body)
    [mail] = mailbox.sent
    assert mail.to == [admin.email]
    assert "s***@example.com" in mail.body and "secret.person" not in mail.body and key not in mail.body


# --- logins and logouts ----------------------------------------------------------------------


def test_signup_login_and_logout_are_recorded(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Login Corp")
    worker = add_worker(client, sign_up, admin, [team_of(admin_db, admin)])
    [joined] = activity(client, admin, type="member_signed_up")
    assert (joined["user_id"], joined["email"], joined["source"]) == (str(worker.user_id), worker.email, "database")

    assert client.post("/activity/read", headers=auth(admin)).status_code == 204
    assert unread(client, admin) == 0
    token = log_in(worker).json()["access_token"]  # straight at Supabase: our web app is not involved
    login = activity(client, admin, type="member_logged_in", user_id=str(worker.user_id))[0]
    assert (login["source"], login["device"], login["unread"]) == ("database", "Chrome · macOS", True)
    assert unread(client, admin) == 1

    assert client.post("/activity/logout", headers={"Authorization": f"Bearer {token}"}).status_code == 204
    assert activity(client, admin)[0]["type"] == "member_logged_out"
    assert client.post("/activity/logout").status_code == 401  # no token, no event

    # A token refresh is not a login, and my own login is not news to me.
    count = len(activity(client, admin, type="member_logged_in"))
    refresh = log_in(admin).json()["refresh_token"]
    httpx.post(f"{settings.supabase_url}/auth/v1/token?grant_type=refresh_token",
               headers={"apikey": settings.supabase_publishable_key}, json={"refresh_token": refresh}).raise_for_status()
    assert len(activity(client, admin, type="member_logged_in")) == count + 1
    assert unread(client, admin) == 2  # the worker's login + logout


def test_a_failed_login_is_shown_to_the_members_organization(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, other = sign_up("Wrong Password Corp"), sign_up("Unrelated Corp")
    worker = add_worker(client, sign_up, admin, [team_of(admin_db, admin)])
    failed = log_in(worker, "wrong-password-1")
    assert failed.status_code == 400
    client.post("/activity/login-failed", json={"email": worker.email.upper(), "code": failed.json()["error_code"]})
    [event] = activity(client, admin, result="failed")
    assert (event["type"], event["reason"], event["source"]) == ("login_failed", "invalid_password", "client")
    assert (event["user_id"], event["email"]) == (str(worker.user_id), worker.email)
    assert activity(client, other, result="failed") == []

    # "Not confirmed" is checked against the database: believed only when it is true.
    claim = {"email": worker.email, "code": "email_not_confirmed"}
    client.post("/activity/login-failed", json=claim)
    assert activity(client, admin, result="failed")[0]["reason"] == "unknown"
    admin_db.execute("update auth.users set email_confirmed_at = null where id = %s", (worker.user_id,))
    client.post("/activity/login-failed", json=claim)
    assert activity(client, admin, result="failed")[0]["reason"] == "email_not_confirmed"


def test_logging_can_never_block_a_login(sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Broken Log Corp")
    admin_db.execute("alter table public.activity_events rename to activity_events_broken")
    try:
        assert log_in(user).status_code == 200
    finally:
        admin_db.execute("alter table public.activity_events_broken rename to activity_events")


# --- who can read ----------------------------------------------------------------------------


def test_members_and_other_organizations_cannot_read_events(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, other = sign_up("Private Corp"), sign_up("Curious Corp")
    member = add_worker(client, sign_up, admin, [team_of(admin_db, admin)])
    mine = {e["id"] for e in activity(client, admin)}
    assert mine
    # Members have a bell too (their own meetings, Feature 3), but none of the admins' events.
    assert activity(client, member) == []
    assert client.get("/activity/unread", headers=auth(member)).json()["count"] == 0
    assert client.post("/activity/read", headers=auth(member)).is_success
    assert client.get("/activity/settings", headers=auth(member)).status_code == 403
    assert client.patch("/activity/settings", headers=auth(member), json={"notify_failed_signups": True}).status_code == 403
    assert mine.isdisjoint(e["id"] for e in activity(client, other))

    # Directly in the database (skipping the API).
    query = "select id from public.activity_events"
    org = org_of(admin_db, team_of(admin_db, admin))
    assert as_role(admin_db, "authenticated", member.claims, query) == []
    assert {str(r["id"]) for r in as_role(admin_db, "authenticated", admin.claims, query)} == mine
    for sql in ("delete from public.activity_events",
                f"insert into public.activity_events (org_id, type) values ('{org}', 'login_failed')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(admin_db, "authenticated", admin.claims, sql)


def test_filters_and_paging(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Filter Corp")
    create_key(client, admin, [team_of(admin_db, admin)], email=new_email())
    client.post("/activity/login-failed", json={"email": admin.email, "code": "invalid_credentials"})
    everything = activity(client, admin)
    assert {e["type"] for e in everything} == {"member_logged_in", "key_emailed", "login_failed"}
    assert [e["type"] for e in activity(client, admin, result="failed")] == ["login_failed"]
    assert "login_failed" not in {e["type"] for e in activity(client, admin, result="ok")}
    assert activity(client, admin, to="2020-01-01") == []
    assert len(activity(client, admin, **{"from": "2020-01-01"})) == len(everything)
    assert [e["id"] for e in activity(client, admin, limit=1, offset=1)] == [everything[1]["id"]]


# --- deleting --------------------------------------------------------------------------------


def test_a_deleted_member_leaves_no_personal_data_in_the_events(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Leaving Corp")
    worker = add_worker(client, sign_up, admin, [team_of(admin_db, admin)])
    assert client.request("DELETE", "/me", headers=auth(worker), json={"confirm": "삭제"}).status_code == 204
    [gone] = activity(client, admin, type="member_deleted_profile")
    assert gone["email"] == f"{worker.email[0]}***@example.com"
    org: UUID = org_of(admin_db, team_of(admin_db, admin))
    rows = admin_db.execute("select * from public.activity_events where org_id = %s", (org,)).fetchall()
    assert worker.email not in json.dumps(rows, default=str) and str(worker.user_id) not in json.dumps(rows, default=str)


def test_retention_deletes_events_after_90_days(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    admin, other = sign_up("Retention Corp"), sign_up("Other Retention Corp")
    for user in (admin, other):
        org = org_of(admin_db, team_of(admin_db, user))
        admin_db.execute("insert into public.activity_events (org_id, type, created_at) "
                         "values (%s, 'key_revoked', now() - interval '91 days'), "
                         "(%s, 'key_revoked', now() - interval '89 days')", (org, org))
    res = client.post("/admin/retention/run", headers=auth(admin)).json()
    assert (res["deleted_activity"], res["activity_days"]) == (1, 90)
    assert len(activity(client, admin, type="key_revoked")) == 1
    assert len(activity(client, other, type="key_revoked")) == 2  # only my own organization


def test_direct_signup_with_a_bad_key_still_creates_no_account(sign_up: SignUp, admin_db: Db) -> None:
    """The trigger was rewritten for the events: it must still be the lock."""
    admin = sign_up("Lock Corp")
    res = auth_signup(new_email(), {"signup_type": "worker", "worker_key": new_key(), "company_name": admin.company_name})
    assert res.status_code >= 400
