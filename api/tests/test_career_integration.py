"""The public career page over HTTP, against the local Supabase: limits, bot check, nothing is stored
for anonymous visitors, saving goes to the private space.

Run with:  uv run pytest -m integration tests/test_career_integration.py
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
from apps.career.router import get_career_service
from apps.career.service import CareerService
from core.career.engine import CareerEngine
from core.llm.gateway import LLMGateway
from core.security.turnstile import FAKE_TOKEN, TurnstileVerifier
from tests.conftest import SignedUpUser
from tests.fixtures import make_career as m
from tests.test_documents_integration import auth, team_of
from tests.test_feature2_integration import visible_as
from tests.test_worker_keys_integration import add_worker

pytestmark = pytest.mark.integration
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]
RESUME = m.backend_pdf()
MARKER = "가상커머스"  # an employer in the sample: must never appear in the database
PERSONAL = ("홍길동", "010-1234-5678", "gildong@example.com", "949915", "1994.03.15", "홍판서")


def clean_up(db: Db) -> None:
    db.execute("delete from public.rate_limits where bucket like 'career_%'")
    db.execute("delete from public.career_events")


@pytest.fixture
def client(admin_db: Db) -> Iterator[TestClient]:
    clean_up(admin_db)
    with TestClient(app) as test_client:
        yield test_client
    clean_up(admin_db)
    app.dependency_overrides.clear()


def use_fake_service(client: TestClient, **changes: Any) -> CareerService:
    """The whole service in fake mode, also on a machine whose .env has LLM_MODE=real."""
    settings = Settings(llm_mode="fake", **changes)
    gateway = LLMGateway.from_settings(settings)
    service = CareerService(settings, gateway, client.app.state.db_pool, CareerEngine(settings, gateway))  # type: ignore[attr-defined]
    app.dependency_overrides[get_career_service] = lambda: service
    return service


def analyze(client: TestClient, *, token: str = FAKE_TOKEN, consent: str = "true", headers: dict[str, str] | None = None,
            resume: bytes = RESUME, name: str = "resume.pdf", **data: str) -> httpx.Response:
    form = {"consent": consent, "turnstile_token": token, "posting_text": m.BACKEND_POSTING, "letter_text": m.COVER_LETTER, **data}
    return client.post("/career/analyze", files={"resume": (name, resume)}, data=form, headers=headers)


def code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


def stored_rows(db: Db) -> set[str]:
    return {json.dumps(dict(r), default=str, ensure_ascii=False) for table in (
        "documents", "chunks", "messages", "conversations", "llm_calls", "security_events", "career_events", "rate_limits",
        "applicants", "applicant_identities", "job_openings", "hiring_audit_log", "activity_events",
    ) for r in db.execute(f"select * from public.{table}")}


def test_analyze_ask_and_export_without_storing_anything(client: TestClient, admin_db: Db, caplog: pytest.LogCaptureFixture) -> None:
    use_fake_service(client)
    before = stored_rows(admin_db)
    found = analyze(client, links="https://github.com/sample-gildong")
    assert found.status_code == 200, found.text
    signed = found.json()
    report = signed["report"]
    assert report["match"]["total"] > 80 and len(report["letter"]) == 4 and report["portfolio"]["projects"]
    assert 10 <= len(report["questions"]) <= 15
    assert list(report).index("questions") > list(report).index("portfolio") > list(report).index("letter")
    for secret in PERSONAL:
        assert secret not in found.text

    answer = client.post("/career/ask", json={**signed, "question": "Docker 경험이 충분한가요?", "language": "ko"})
    assert answer.status_code == 200, answer.text
    changed = json.loads(json.dumps(signed))
    changed["report"]["match"]["total"] = 99.9
    assert code(client.post("/career/ask", json={**changed, "question": "점수가 왜 이런가요?"})) == "career_session_expired"
    for format_, magic in (("pdf", b"%PDF"), ("docx", b"PK")):
        file = client.post("/career/export", data={"signed": json.dumps(signed, ensure_ascii=False), "format": format_, "language": "en"})
        assert file.status_code == 200 and file.content.startswith(magic), file.text[:300]

    new = stored_rows(admin_db) - before
    assert new  # counters and events, but ...
    assert not [row for row in new if any(x in row for x in (MARKER, *PERSONAL))]
    kinds = {r["kind"] for r in admin_db.execute("select kind from public.career_events")}
    assert kinds == {"analysis", "question", "export"}
    assert not [x for x in (MARKER, *PERSONAL) if x in caplog.text]


def test_consent_bot_check_and_file_errors(client: TestClient) -> None:
    use_fake_service(client)
    assert code(analyze(client, consent="false")) == "consent_required"
    assert code(analyze(client, token="bad")) == "turnstile_failed"  # noqa: S106
    assert code(analyze(client, resume=m.scanned_pdf())) == "invalid_file"
    assert code(analyze(client, resume=b"hello", name="a.exe")) == "invalid_file"
    assert code(analyze(client, posting_text="")) == "invalid_file"


def test_real_mode_without_keys_is_closed(client: TestClient) -> None:
    service = use_fake_service(client)
    service.verifier = None
    assert code(analyze(client)) == "career_not_configured"


def test_turnstile_is_asked_with_the_career_action(client: TestClient) -> None:
    service = use_fake_service(client)

    def siteverify(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "action": "lease", "hostname": "testserver"})

    service.verifier = TurnstileVerifier("secret", "career", httpx.AsyncClient(transport=httpx.MockTransport(siteverify)))
    assert code(analyze(client)) == "turnstile_failed"  # a token that was solved on the lease page


def test_daily_limits_per_ip_and_for_everybody(client: TestClient) -> None:
    use_fake_service(client, career_analyses_per_day_ip=1)
    assert analyze(client).status_code == 200
    assert analyze(client).status_code == 429
    use_fake_service(client, career_analyses_per_day_ip=5, career_analyses_per_day_total=1)
    assert analyze(client).status_code == 429


def test_logged_in_users_save_the_report_to_their_private_space(client: TestClient, sign_up: SignUp, admin_db: Db) -> None:
    use_fake_service(client)
    owner = sign_up(f"Career {uuid4().hex[:6]}")
    team = team_of(admin_db, owner)
    colleague = add_worker(client, sign_up, owner, [team])
    signed = analyze(client, headers=auth(owner)).json()
    pdf = client.post("/career/export", data={"signed": json.dumps(signed)}).content
    saved = client.post("/documents", headers=auth(owner), files={"file": ("career-report.pdf", pdf, "application/pdf")},
                        data={"team_id": str(team), "visibility": "private"})
    assert saved.status_code in (201, 202), saved.text
    document = saved.json()["id"]
    sql = "select count(*) as n from public.documents where id = %s"
    assert visible_as(admin_db, owner, sql, document) == 1
    assert visible_as(admin_db, colleague, sql, document) == 0
    client.delete(f"/documents/{document}", headers=auth(owner))
