"""The HR tool against the local Supabase: who sees what (RLS), blind mode, audit log, retention.

Run with:  uv run pytest -m integration tests/test_hiring_integration.py
"""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import Settings
from app.main import app
from apps.hiring.router import get_engine, get_worker
from apps.hiring.worker import HiringWorker
from core.career.engine import CareerEngine
from core.career.privacy import mentions_protected
from core.llm.errors import AllModelsFailedError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage
from tests.conftest import SignedUpUser
from tests.fixtures import make_career as m
from tests.test_documents_integration import SignUp, auth, team_of
from tests.test_feature2_integration import visible_as
from tests.test_meetings_integration import execute_as
from tests.test_worker_keys_integration import add_worker

pytestmark = pytest.mark.integration
Db = psycopg.Connection[DictRow]
RESUMES = {"a.pdf": m.backend_pdf(), "b.docx": m.frontend_docx(), "c.hwpx": m.ai_hwpx()}
# Personal and protected data of the three resumes. None of it may be stored (except the name and the
# contact data, in the identity table) or sent to a model.
PERSONAL = ["홍길동", "김가상", "이견본", "010-1234-5678", "010-9876-5432", "gildong@example.com", "gasang@example.com", "서울특별시"]
PROTECTED = ["949915", "1994.03.15", "만 32세", "미혼", "기혼", "강원 가상시", "무교", "홍판서", "춘섬", "1998년", "1990-11-21", "만 36세",
             "육군", "서울가상대학교", "부산견본대학교", "대전가상대학교", "2013.03", "2017.03 ~"]


class Hiring:
    """The app in fake mode, and a worker that runs only when a test says so. It keeps every prompt."""

    def __init__(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = client
        settings = Settings(llm_mode="fake")
        self.gateway = LLMGateway.from_settings(settings)
        self.sent: list[str] = []
        for name in ("generate_json", "generate", "classify"):
            if hasattr(self.gateway, name):
                monkeypatch.setattr(self.gateway, name, self._recording(getattr(self.gateway, name)))
        self.engine = CareerEngine(settings, self.gateway)
        self.worker = HiringWorker(app.state.db_pool, self.gateway, self.engine, settings)
        app.dependency_overrides[get_engine] = lambda: self.engine
        app.dependency_overrides[get_worker] = lambda: self.worker

    def _recording(self, call: Any) -> Any:
        async def wrapper(messages: Any, *args: Any, **kwargs: Any) -> Any:
            self.sent.append("\n".join(x.content if isinstance(x, ChatMessage) else str(x) for x in messages) if isinstance(messages, list) else str(messages))
            return await call(messages, *args, **kwargs)
        return wrapper

    def opening(self, user: SignedUpUser, **changes: Any) -> dict[str, Any]:
        found = self.client.post("/hiring/criteria", headers=auth(user), json={"description": m.BACKEND_POSTING})
        assert found.status_code == 200, found.text
        x = found.json()
        body = {"title": x["title"], "description": m.BACKEND_POSTING, "criteria": x["criteria"], "min_years": x["min_years"],
                "education": x["education"], **changes}
        res = self.client.post("/hiring/openings", headers=auth(user), json=body)
        assert res.status_code == 201, res.text
        return dict(res.json())

    def upload(self, user: SignedUpUser, opening: dict[str, Any], files: dict[str, bytes] | None = None, **data: Any) -> httpx.Response:
        return self.client.post("/hiring/applicants", headers=auth(user), files=[("files", (n, d)) for n, d in (files or RESUMES).items()],
                                data={"opening_id": opening["id"], "consent": "true", **data})

    def ranking(self, user: SignedUpUser, opening: dict[str, Any]) -> list[dict[str, Any]]:
        res = self.client.get(f"/hiring/openings/{opening['id']}/applicants", headers=auth(user))
        assert res.status_code == 200, res.text
        return list(res.json())

    def process(self, rows: list[dict[str, Any]]) -> None:
        assert self.client.portal is not None
        for row in rows:
            assert self.client.portal.call(self.worker.run_next, UUID(row["id"]))


@pytest.fixture
def hiring(monkeypatch: pytest.MonkeyPatch, admin_db: Db) -> Iterator[Hiring]:
    monkeypatch.setattr(HiringWorker, "start", lambda self: None)  # no background loop in these tests
    try:
        with TestClient(app) as client:
            yield Hiring(client, monkeypatch)
    finally:
        app.dependency_overrides.clear()


def code(res: httpx.Response) -> str:
    return str(res.json()["detail"]["code"])


def audit(client: TestClient, admin: SignedUpUser) -> list[tuple[str, int | None]]:
    res = client.get("/hiring/audit", headers=auth(admin))
    assert res.status_code == 200, res.text
    return [(x["action"], x["applicant_number"]) for x in reversed(res.json())]


def test_upload_rank_open_and_export(hiring: Hiring, sign_up: SignUp, admin_db: Db) -> None:
    admin, client = sign_up("Hiring Co"), hiring.client
    opening = hiring.opening(admin)
    hiring.sent.clear()
    res = hiring.upload(admin, opening, {**RESUMES, "scan.pdf": m.scanned_pdf()})
    assert res.status_code == 201, res.text
    assert res.json()["added"] == [1, 2, 3] and [x["filename"] for x in res.json()["rejected"]] == ["scan.pdf"]

    # The ranking with evidence is there before any model wrote a word.
    rows = hiring.ranking(admin, opening)
    assert [r["number"] for r in rows] == [1, 3, 2] and {r["status"] for r in rows} == {"processing"}
    assert rows[0]["total"] > rows[1]["total"] > rows[2]["total"]
    assert all(r["evidence"] for r in rows[0]["match"]["requirements"] if r["status"] == "met")
    hiring.process(rows)
    after = hiring.ranking(admin, opening)
    assert [(r["number"], r["total"]) for r in after] == [(r["number"], r["total"]) for r in rows]
    assert {r["status"] for r in after} == {"ready"}

    # Blind mode: nothing personal or protected reached a model, the ranking or the applicant page.
    assert hiring.sent
    everything = "\n".join(hiring.sent)
    detail = client.get(f"/hiring/applicants/{rows[0]['id']}", headers=auth(admin))
    for secret in PERSONAL + PROTECTED:
        assert secret not in everything, secret
        assert secret not in detail.text and secret not in json.dumps(after, ensure_ascii=False), secret
    stored = json.dumps([dict(r) for r in admin_db.execute("select * from public.applicants where opening_id = %s", (opening["id"],))],
                        default=str, ensure_ascii=False)
    assert not [s for s in PERSONAL + PROTECTED if s in stored]
    identities = json.dumps([dict(r) for r in admin_db.execute(
        "select i.* from public.applicant_identities i join public.applicants a on a.id = i.applicant_id where a.opening_id = %s", (opening["id"],))],
        default=str, ensure_ascii=False)
    assert not [s for s in PROTECTED if s in identities]  # name and contact only

    body = detail.json()
    assert {"name", "contact", "birth", "school", "protected", "family"} <= set(body["removed"])
    assert body["summary"]["summary"]["ko"] and 10 <= len(body["questions"]) <= 15
    assert list(body).index("questions") > list(body).index("match")
    assert not mentions_protected(json.dumps(body["summary"], ensure_ascii=False))
    assert body["portfolio"]["projects"] and all(p["url"] is None for p in body["portfolio"]["projects"])
    assert body["banner"]["ko"].startswith("AI 평가는 참고용이며")

    who = client.post(f"/hiring/applicants/{rows[0]['id']}/identity", headers=auth(admin)).json()
    assert who["full_name"] == "홍길동" and who["emails"] == ["gildong@example.com"]
    file = client.get(f"/hiring/applicants/{rows[0]['id']}/export?format=docx&language=en", headers=auth(admin))
    assert file.status_code == 200 and file.content.startswith(b"PK")
    assert client.delete(f"/hiring/applicants/{rows[2]['id']}", headers=auth(admin)).status_code == 204
    assert audit(client, admin) == [("opening_created", None), ("uploaded", 1), ("uploaded", 2), ("uploaded", 3), ("viewed", 1),
                                    ("revealed", 1), ("viewed", 1), ("exported", 1), ("deleted", 2)]

    # One notification for the whole upload, for the person who uploaded.
    events = [e for e in client.get("/activity", headers=auth(admin)).json()["items"] if e["type"].startswith("applicants_")]
    assert [(e["type"], e["opening_title"], e["unread"]) for e in events] == [("applicants_processed", opening["title"], True)]


def test_only_admins_and_hiring_users_and_never_another_organization(hiring: Hiring, sign_up: SignUp, admin_db: Db) -> None:
    client = hiring.client
    admin, stranger = sign_up("Hiring A"), sign_up("Hiring B")
    team = team_of(admin_db, admin)
    member, recruiter = add_worker(client, sign_up, admin, [team]), add_worker(client, sign_up, admin, [team])
    assert client.patch(f"/members/{recruiter.user_id}/hiring", headers=auth(member), json={"allowed": True}).status_code == 403
    assert client.patch(f"/members/{recruiter.user_id}/hiring", headers=auth(stranger), json={"allowed": True}).status_code == 404
    assert client.patch(f"/members/{recruiter.user_id}/hiring", headers=auth(admin), json={"allowed": True}).status_code == 204
    assert [client.get("/me", headers=auth(u)).json()["can_hire"] for u in (admin, recruiter, member)] == [True, True, False]
    assert {x["user_id"]: x["can_hire"] for x in client.get("/members", headers=auth(admin)).json()}[str(recruiter.user_id)] is True

    opening = hiring.opening(recruiter)
    assert hiring.upload(recruiter, opening, {"a.pdf": RESUMES["a.pdf"]}).status_code == 201
    applicant = hiring.ranking(admin, opening)[0]["id"]

    calls = [("GET", "/hiring/info"), ("GET", "/hiring/openings"), ("GET", f"/hiring/openings/{opening['id']}/applicants"),
             ("GET", f"/hiring/applicants/{applicant}"), ("POST", f"/hiring/applicants/{applicant}/identity"),
             ("GET", f"/hiring/applicants/{applicant}/export"), ("DELETE", f"/hiring/applicants/{applicant}"),
             ("POST", f"/hiring/openings/{opening['id']}/rescore"), ("DELETE", f"/hiring/openings/{opening['id']}")]
    for method, path in calls:
        assert code(client.request(method, path, headers=auth(member))) == "not_hiring", path
        if opening["id"] in path or applicant in path:
            assert client.request(method, path, headers=auth(stranger)).status_code == 404, path
    assert client.get("/hiring/openings", headers=auth(stranger)).json() == []
    assert hiring.upload(stranger, opening).status_code == 404
    assert client.get("/hiring/audit", headers=auth(recruiter)).status_code == 403

    # The same without the API: the database itself refuses.
    for table in ("job_openings", "applicants"):
        sql = f"select count(id) as n from public.{table}"
        assert [visible_as(admin_db, u, sql) for u in (admin, recruiter, member, stranger)] == [1, 1, 0, 0], table
    log = "select count(*) as n from public.hiring_audit_log"
    assert visible_as(admin_db, admin, log) > 0 and [visible_as(admin_db, u, log) for u in (recruiter, member, stranger)] == [0, 0, 0]
    for function in ("open_applicant", "reveal_applicant"):
        sql = f"select count(*) as n from public.{function}(%s)"
        assert [visible_as(admin_db, u, sql, applicant) for u in (member, stranger)] == [0, 0]
    for sql in ("select count(lines) as n from public.applicants", "select count(*) as n from public.applicant_identities"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):  # only through the functions that write the log
            visible_as(admin_db, admin, sql)
    for sql in ("update public.profiles set can_hire = true", "update public.applicants set total = 100", "delete from public.hiring_audit_log"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            execute_as(admin_db, recruiter, sql)

    # Taking the permission away works at once.
    client.patch(f"/members/{recruiter.user_id}/hiring", headers=auth(admin), json={"allowed": False})
    assert code(client.get("/hiring/openings", headers=auth(recruiter))) == "not_hiring"


def test_edited_weights_and_rescore(hiring: Hiring, sign_up: SignUp) -> None:
    admin, client = sign_up("Rescore Co"), hiring.client
    opening = hiring.opening(admin)
    hiring.upload(admin, opening)
    before = {r["number"]: r["total"] for r in hiring.ranking(admin, opening)}
    criteria = [{**c, "weight": 10 if "Kafka" in c["skills"] else 1} for c in opening["criteria"]]
    path = f"/hiring/openings/{opening['id']}"
    changed = client.patch(path, headers=auth(admin), json={"criteria": criteria}).json()
    assert changed["needs_rescore"] is True
    assert {r["number"]: r["total"] for r in hiring.ranking(admin, opening)} == before  # nothing changes silently
    rows = client.post(f"{path}/rescore", headers=auth(admin)).json()
    after = {r["number"]: r["total"] for r in rows}
    assert after[1] > before[1] and after[3] < before[3]
    assert client.get(path, headers=auth(admin)).json()["needs_rescore"] is False
    assert client.post(f"{path}/rescore", headers=auth(admin)).json()[0]["total"] == rows[0]["total"]  # same input, same score
    assert audit(client, admin).count(("rescored", 1)) == 2


def test_portfolio_weight_uses_only_the_rule_rating(hiring: Hiring, sign_up: SignUp) -> None:
    admin, client = sign_up("Portfolio Co"), hiring.client
    opening = hiring.opening(admin, portfolio_weight=0.2)
    hiring.upload(admin, opening, {"a.pdf": RESUMES["a.pdf"]})
    rows = hiring.ranking(admin, opening)
    assert "portfolio" not in [c["id"] for c in rows[0]["match"]["components"]]
    hiring.process(rows)
    detail = client.get(f"/hiring/applicants/{rows[0]['id']}", headers=auth(admin)).json()
    part = next(c for c in detail["match"]["components"] if c["id"] == "portfolio")
    assert part["weight"] == pytest.approx(0.2, abs=0.01)
    assert part["score"] == pytest.approx((detail["portfolio"]["rating"] - 1) / 4 * 100, abs=0.2)


def test_criteria_about_protected_attributes_are_refused(hiring: Hiring, sign_up: SignUp) -> None:
    admin, client = sign_up("Fair Co"), hiring.client
    for text in ("35세 이하 우대", "남성 지원자 우대", "미혼 우대", "서울 소재 대학 출신학교 우대"):
        res = client.post("/hiring/openings", headers=auth(admin), json={
            "title": "백엔드", "criteria": [{"id": "x", "text": text, "required": False}]})
        assert res.status_code == 422 and code(res) == "protected_criterion", text
    found = client.post("/hiring/criteria", headers=auth(admin), json={"description": m.BACKEND_POSTING + "\n- 남성 지원자 우대"}).json()
    assert not any("남성" in c["text"] for c in found["criteria"])


def test_consent_limits_and_closed_openings(hiring: Hiring, sign_up: SignUp) -> None:
    admin, client = sign_up("Limits Co"), hiring.client
    opening = hiring.opening(admin)
    assert code(hiring.upload(admin, opening, consent="false")) == "consent_required"
    assert code(hiring.upload(admin, opening, {f"{i}.pdf": b"x" for i in range(11)})) == "too_many_files"
    closed = client.patch(f"/hiring/openings/{opening['id']}", headers=auth(admin), json={"status": "closed"}).json()
    assert closed["closed_at"] and closed["delete_on"]
    assert code(hiring.upload(admin, opening)) == "opening_closed"
    reopened = client.patch(f"/hiring/openings/{opening['id']}", headers=auth(admin), json={"status": "open"}).json()
    assert reopened["closed_at"] is None and reopened["delete_on"] is None


def test_retention_deletes_applicants_and_keeps_the_log(hiring: Hiring, sign_up: SignUp, admin_db: Db) -> None:
    admin, client = sign_up("Retention Co"), hiring.client
    old, recent = hiring.opening(admin), hiring.opening(admin)
    for opening in (old, recent):
        hiring.upload(admin, opening, {"a.pdf": RESUMES["a.pdf"]})
        client.patch(f"/hiring/openings/{opening['id']}", headers=auth(admin), json={"status": "closed"})
    admin_db.execute("update public.job_openings set closed_at = now() - interval '181 days' where id = %s", (old["id"],))
    ids = [r["id"] for r in hiring.ranking(admin, old)]
    res = client.post("/admin/retention/run", headers=auth(admin))
    assert res.status_code == 200 and res.json()["deleted_applicants"] == 1, res.text
    assert hiring.ranking(admin, old) == [] and len(hiring.ranking(admin, recent)) == 1
    for table in ("applicants where id", "applicant_identities where applicant_id", "applicant_jobs where applicant_id"):
        assert admin_db.execute(f"select 1 from public.{table} = any(%s::uuid[])", (ids,)).fetchall() == []
    entry = client.get(f"/hiring/audit?opening_id={old['id']}", headers=auth(admin)).json()[0]
    assert entry["action"] == "deleted" and entry["by_system"] and entry["applicant_number"] == 1


def test_a_failed_job_keeps_the_score_and_tells_the_uploader(hiring: Hiring, sign_up: SignUp, admin_db: Db, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, client = sign_up("Failing Co"), hiring.client
    opening = hiring.opening(admin)
    hiring.upload(admin, opening, {"a.pdf": RESUMES["a.pdf"]})
    rows = hiring.ranking(admin, opening)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise AllModelsFailedError("career", [])

    monkeypatch.setattr(hiring.gateway, "generate_json", broken)
    for _ in range(3):
        admin_db.execute("update public.applicant_jobs set run_after = now() where applicant_id = %s", (rows[0]["id"],))
        hiring.process(rows)
    [row] = hiring.ranking(admin, opening)
    assert row["status"] == "failed" and row["error_code"] == "ai_failed" and row["total"] == rows[0]["total"]
    events = [e["type"] for e in client.get("/activity", headers=auth(admin)).json()["items"]]
    assert events.count("applicants_failed") == 1


def test_openings_are_deleted_with_everything(hiring: Hiring, sign_up: SignUp, admin_db: Db) -> None:
    admin, client = sign_up(f"Delete {uuid4().hex[:4]}"), hiring.client
    opening = hiring.opening(admin)
    hiring.upload(admin, opening)
    assert client.delete(f"/hiring/openings/{opening['id']}", headers=auth(admin)).status_code == 204
    assert admin_db.execute("select 1 from public.applicants where opening_id = %s", (opening["id"],)).fetchall() == []
    assert [a for a, _ in audit(client, admin)].count("deleted") == 3
