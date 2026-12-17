"""The public lease checker over HTTP, against the local Supabase: limits, bot check, nothing is
stored for anonymous users, saving goes to the private space.

Run with:  uv run pytest -m integration tests/test_lease_integration.py
"""

import json
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings
from app.main import app
from apps.lease.router import get_lease_service
from apps.lease.service import LeaseService
from core.security.turnstile import FAKE_TOKEN, TurnstileVerifier
from core.llm.gateway import LLMGateway
from tests.conftest import SignedUpUser
from tests.fixtures.make_lease import risky_contract_pages, risky_registry_pdf, safe_contract_pages, scans
from tests.test_documents_integration import auth, team_of
from tests.test_feature2_integration import visible_as
from tests.test_worker_keys_integration import add_worker

pytestmark = pytest.mark.integration
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]
MARKER = "가상동 123-45"  # part of the sample's address: must never appear in the database


@pytest.fixture
def client(admin_db: Db) -> Iterator[TestClient]:
    admin_db.execute("delete from public.rate_limits where bucket like 'lease_%'")
    admin_db.execute("delete from public.lease_events")
    with TestClient(app) as test_client:
        yield test_client
    admin_db.execute("delete from public.rate_limits where bucket like 'lease_%'")
    admin_db.execute("delete from public.lease_events")
    app.dependency_overrides.clear()


def use_fake_service(client: TestClient, **changes: Any) -> LeaseService:
    """The whole service in fake mode, also on a machine whose .env has LLM_MODE=real."""
    settings = Settings(llm_mode="fake", **changes)
    service = LeaseService(settings, LLMGateway.from_settings(settings), client.app.state.db_pool)  # type: ignore[attr-defined]
    app.dependency_overrides[get_lease_service] = lambda: service
    return service


def extract(client: TestClient, *, token: str = FAKE_TOKEN, headers: dict[str, str] | None = None, consent: str = "true",
            pages: list[bytes] | None = None, registry: list[bytes] | None = None) -> httpx.Response:
    files = [("pages", (f"{i}.jpg", p, "image/jpeg")) for i, p in enumerate(pages or PAGES)]
    files += [("registry", (f"{i}.jpg", p, "image/jpeg")) for i, p in enumerate(registry or [])]
    return client.post("/lease/extract", files=files, data={"consent": consent, "turnstile_token": token}, headers=headers)


PAGES = risky_contract_pages()
REGISTRY = scans(risky_registry_pdf())


def analyze(client: TestClient, headers: dict[str, str] | None = None) -> dict[str, Any]:
    found = extract(client, registry=REGISTRY, headers=headers)
    assert found.status_code == 200, found.text
    body = {k: found.json()[k] for k in ("session", "contract", "contract_meta", "registry", "registry_meta")}
    checked = client.post("/lease/check", json=body)
    assert checked.status_code == 200, checked.text
    return checked.json()


def code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


def counts(db: Db) -> dict[str, int]:
    return {r["kind"]: r["n"] for r in db.execute("select kind, count(*)::int as n from public.lease_events group by kind")}


def stored_rows(db: Db) -> set[str]:
    """Every row that a contract could have ended up in. Compare before and after: the local database
    can hold documents of other tests (a logged-in E2E user saves this contract on purpose)."""
    return {json.dumps(dict(r), default=str, ensure_ascii=False) for table in (
        "documents", "chunks", "messages", "conversations", "llm_calls", "security_events", "lease_events", "rate_limits",
    ) for r in db.execute(f"select * from public.{table}")}


def test_anonymous_analysis_works_and_stores_nothing(client: TestClient, admin_db: Db) -> None:
    use_fake_service(client)
    before = stored_rows(admin_db)
    objects = admin_db.execute("select count(*)::int as n from storage.objects").fetchone()
    documents = admin_db.execute("select count(*)::int as n from public.documents").fetchone()
    signed = analyze(client)
    assert signed["report"]["overall"] == "high"

    answer = client.post("/lease/ask", json={**signed, "question": "보증금은 얼마인가요?", "language": "ko"})
    assert answer.status_code == 200 and answer.json()["found"] and answer.json()["citations"][0]["id"] == "field.deposit"
    for kind, magic in (("pdf", b"%PDF-"), ("docx", b"PK")):
        res = client.post("/lease/export", data={"signed": json.dumps(signed), "format": kind, "language": "en"})
        assert res.status_code == 200 and res.content.startswith(magic) and "attachment" in res.headers["content-disposition"]

    assert admin_db.execute("select count(*)::int as n from storage.objects").fetchone() == objects
    assert admin_db.execute("select count(*)::int as n from public.documents").fetchone() == documents
    new = stored_rows(admin_db) - before
    assert new  # the counters and usage events: the comparison does see what this request wrote
    text = "\n".join(new)
    for secret in (MARKER, "가상빌라", "김철수", "홍길동", "박영수", "010-1234"):
        assert secret not in text
    seen = counts(admin_db)
    assert seen["analysis"] == 1 and seen["check"] == 1 and seen["question"] == 1 and seen["export"] == 2
    assert seen["data_api"] == 13  # 1 address search + 12 months


def test_uploads_never_touch_the_disk(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Starlette would write files above 1 MB to a temporary file; app/main.py raises that limit."""
    import tempfile

    def refuse(self: Any) -> None:
        raise AssertionError("an upload was written to disk")

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", refuse)
    use_fake_service(client)
    big = PAGES[0] + b"\0" * 2_000_000
    assert extract(client, pages=[big, PAGES[1]]).status_code == 200


def test_limit_per_ip_then_friendly_429(client: TestClient, admin_db: Db) -> None:
    use_fake_service(client, lease_analyses_per_day_ip=2)
    assert [extract(client).status_code for _ in range(3)] == [200, 200, 429]
    refused = extract(client)
    assert code(refused) == "rate_limited" and refused.json()["detail"]["limit"] == "lease_ip_day"
    assert counts(admin_db) == {"analysis": 2, "rate_limited": 2}


def test_global_cap_stops_everybody(client: TestClient, sign_up: SignUp) -> None:
    use_fake_service(client, lease_analyses_per_day_ip=100, lease_analyses_per_day_total=2)
    user = sign_up("Lease Cap Corp")
    assert extract(client).status_code == 200 and extract(client, headers=auth(user)).status_code == 200
    refused = extract(client, headers=auth(user))
    assert refused.status_code == 429 and refused.json()["detail"]["limit"] == "lease_total_day"


def test_logged_in_users_have_their_own_higher_limit(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    use_fake_service(client, lease_analyses_per_day_ip=1, lease_analyses_per_day_user=2)
    user = sign_up("Lease User Corp")
    assert [extract(client).status_code for _ in range(2)] == [200, 429]
    assert [extract(client, headers=auth(user)).status_code for _ in range(3)] == [200, 200, 429]
    # ... and nothing tells the employer who checked a lease.
    for table in ("llm_calls", "security_events"):
        row = admin_db.execute(f"select count(*)::int as n from public.{table} where user_id = %s", (user.user_id,)).fetchone()
        assert row == {"n": 0}
    assert extract(client, headers={"Authorization": "Bearer broken"}).status_code == 401


def test_turnstile_is_verified_on_the_server(client: TestClient, admin_db: Db) -> None:
    service = use_fake_service(client)
    asked: list[bytes] = []

    def cloudflare(request: httpx.Request) -> httpx.Response:
        asked.append(request.content)
        return httpx.Response(200, json={"success": b"response=good" in request.content, "action": "lease", "error-codes": []})

    service.verifier = TurnstileVerifier("test-secret", "lease", httpx.AsyncClient(transport=httpx.MockTransport(cloudflare)))
    before = admin_db.execute("select count(*)::int as n from public.security_events where type = 'turnstile_failed'").fetchone()
    refused = extract(client, token="bad")  # noqa: S106
    assert refused.status_code == 403 and code(refused) == "turnstile_failed"
    assert extract(client, token="good").status_code == 200 and len(asked) == 2  # noqa: S106
    after = admin_db.execute("select count(*)::int as n from public.security_events where type = 'turnstile_failed'").fetchone()
    assert before and after and after["n"] == before["n"] + 1
    assert counts(admin_db) == {"turnstile_failed": 1, "analysis": 1}  # a refused bot costs no analysis
    service.verifier = None  # real mode without a secret key
    assert extract(client).status_code == 503


def test_bad_requests_cost_nothing(client: TestClient, admin_db: Db) -> None:
    use_fake_service(client)
    assert code(extract(client, consent="false")) == "consent_required"
    assert code(extract(client, pages=[b"%PDF-1.7 not a picture"])) == "invalid_file"
    assert code(extract(client, pages=[PAGES[0]] * 7)) == "invalid_file"
    assert counts(admin_db) == {}


def test_changed_report_and_wrong_session_are_refused(client: TestClient) -> None:
    use_fake_service(client, lease_checks_per_session=2)
    signed = analyze(client)
    forged = {**signed, "report": {**signed["report"], "overall": "ok"}}
    assert client.post("/lease/ask", json={**forged, "question": "안전한가요?"}).status_code == 410
    assert client.post("/lease/export", data={"signed": json.dumps(forged)}).status_code == 410
    body = {"session": "a.b", "contract": {}}
    assert client.post("/lease/check", json=body).status_code == 410
    found = extract(client).json()
    body = {"session": found["session"], "contract": found["contract"]}
    assert [client.post("/lease/check", json=body).status_code for _ in range(3)] == [200, 200, 429]


def test_question_limit(client: TestClient) -> None:
    use_fake_service(client, lease_questions_per_day_ip=1)
    signed = analyze(client)
    ask = {**signed, "question": "월세가 있나요?", "language": "en"}
    assert [client.post("/lease/ask", json=ask).status_code for _ in range(2)] == [200, 429]


def test_saved_report_is_private(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    """What the web page does for "save to my documents": the PDF goes to POST /documents."""
    use_fake_service(client)
    owner = sign_up("Lease Save Corp")
    signed = analyze(client, auth(owner))
    files = [("pages", (f"{i}.jpg", p, "image/jpeg")) for i, p in enumerate(PAGES)]
    pdf = client.post("/lease/export", data={"signed": json.dumps(signed), "format": "pdf"}, files=files)
    assert pdf.status_code == 200
    saved = client.post("/documents", headers=auth(owner), files={"file": ("임대차-보고서.pdf", pdf.content, "application/pdf")},
                        data={"team_id": str(team_of(admin_db, owner)), "visibility": "private"})  # fmt: skip
    assert saved.status_code in (200, 201, 202), saved.text
    document_id = (saved.json().get("document") or saved.json())["id"]
    sql = "select count(*) as n from public.documents where id = %s"
    assert visible_as(admin_db, owner, sql, document_id) == 1
    for other in (sign_up(f"Other Corp {uuid4().hex[:6]}"), add_worker(client, sign_up, owner, [team_of(admin_db, owner)])):  # a colleague too
        assert visible_as(admin_db, other, sql, document_id) == 0
    assert client.delete(f"/documents/{document_id}", headers=auth(owner)).status_code in (200, 204)


def test_admins_see_totals_and_nobody_reads_the_table(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    use_fake_service(client)
    assert extract(client, pages=safe_contract_pages()).status_code == 200
    admin = sign_up("Lease Admin Corp")
    res = client.get("/admin/metrics/lease", headers=auth(admin))
    assert res.status_code == 200 and res.json()["totals"]["analyses"] == 1 and res.json()["series"][-1]["analyses"] == 1
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        visible_as(admin_db, admin, "select count(*) as n from public.lease_events")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), admin_db.transaction():
        admin_db.execute("set local role anon")
        admin_db.execute("select * from public.lease_usage(now() - interval '1 day', now())")


def test_settings_have_the_keys_only_as_secrets() -> None:
    """SecretStr prints as ********, so a logged settings object never shows a key."""
    for name in ("turnstile_secret_key", "juso_confm_key", "data_go_kr_service_key"):
        assert "SecretStr" in str(Settings.model_fields[name].annotation), name
