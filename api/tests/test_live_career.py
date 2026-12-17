"""Live: the career assistant with the REAL models. Run ONCE, needs `supabase start` and the keys in .env:

    uv run pytest -m live tests/test_live_career.py -s

Quota per run: about 8 Gemini calls for the job seeker, 15 for the HR ranking and a few Groq guard calls.
All documents are fictional. The third test reviews a real PUBLIC repository and runs only with
LIVE_PORTFOLIO_URL=https://github.com/owner/repo. The bias pairs: `python -m evals.career_bias.run --live`.
"""

import os
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from apps.career.router import get_career_service
from apps.career.service import CareerService
from core.career.privacy import mentions_protected
from core.security.turnstile import FakeVerifier
from tests.fixtures import make_career as m
from tests.test_documents_integration import SignUp, auth

pytestmark = pytest.mark.live
settings = get_settings()
PERSONAL = ("홍길동", "010-1234-5678", "gildong@example.com", "949915")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    if settings.llm_mode == "fake" or not settings.gemini_api_key:
        pytest.skip("needs LLM_MODE=real and GEMINI_API_KEY")
    with TestClient(app) as test_client:
        real: CareerService = app.state.career
        # Only the bot check is replaced: a test has no browser. Models, guard and web are real.
        service = CareerService(settings, real.gateway, app.state.db_pool, real.engine, verifier=FakeVerifier())
        app.dependency_overrides[get_career_service] = lambda: service
        yield test_client
        app.dependency_overrides.clear()


def analyze(client: TestClient, files: dict[str, Any], **data: str) -> dict[str, Any]:
    started = time.monotonic()
    res = client.post("/career/analyze", files=files, data={"consent": "true", "turnstile_token": "fake-turnstile-ok", **data})
    assert res.status_code == 200, res.text
    print(f"\nanalysis: {time.monotonic() - started:.0f} s")
    return dict(res.json())


def test_job_seeker_analysis(client: TestClient) -> None:
    """Resume PDF + screenshot of the posting (vision) + 자기소개서 + design portfolio PDF (vision)."""
    signed = analyze(client, {"resume": ("resume.pdf", m.backend_pdf()), "posting": ("posting.png", m.posting_png()),
                              "portfolio": ("portfolio.pdf", m.design_pdf())}, letter_text=m.COVER_LETTER)
    report = signed["report"]
    print("posting:", report["posting"]["title"], "|", report["posting"]["company"], "| score:", report["match"]["total"])
    for r in report["match"]["requirements"]:
        print(f"  {r['status']:<9}{'필수' if r['required'] else '우대'} {r['text']} {r['matched']}")
    print("advice by_ai:", report["advice"]["by_ai"], [x["title"]["ko"] for x in report["advice"]["improvements"]])
    for entry in report["letter"]:
        f = entry["feedback"]
        print("letter:", entry["item"]["kind"], entry["item"]["with_spaces"], "| rejected:", f and f["rejected"], "| rewrite:", f and f["rewrite"])
    portfolio = report["portfolio"]
    print("portfolio by_ai:", portfolio["by_ai"], portfolio["rating"], [(s["criterion"], s["score"], s["by_ai"]) for p in portfolio["projects"] for s in p["scores"]])
    print("recommendations:", [x["text"]["ko"] for x in portfolio["recommendations"]])
    print("questions:", len(report["questions"]), [(q["group"], q["question"]["ko"]) for q in report["questions"]])
    asked = client.post("/career/ask", json={**signed, "question": "가장 부족한 요건은 무엇인가요?", "language": "ko"})
    print("answer:", asked.json())

    assert report["match"]["total"] > 70 and report["advice"]["by_ai"]
    assert 10 <= len(report["questions"]) <= 15 and len(report["letter"]) == 4
    assert not [x for x in PERSONAL if x in str(signed)]
    assert asked.status_code == 200 and asked.json()["found"] and asked.json()["citations"]


def test_hr_ranking(client: TestClient, sign_up: SignUp) -> None:
    admin = sign_up("Live Hiring Co")
    found = client.post("/hiring/criteria", headers=auth(admin), json={"description": m.BACKEND_POSTING}).json()
    print("\ncriteria:", [(c["text"], c["required"], c["skills"], c["match"]) for c in found["criteria"]], found["min_years"], found["education"])
    opening = client.post("/hiring/openings", headers=auth(admin), json={k: found[k] for k in ("title", "criteria", "min_years", "education")}).json()
    files = [("files", ("a.pdf", m.backend_pdf())), ("files", ("b.docx", m.frontend_docx())), ("files", ("c.hwpx", m.ai_hwpx()))]
    added = client.post("/hiring/applicants", headers=auth(admin), files=files, data={"opening_id": opening["id"], "consent": "true"})
    assert added.status_code == 201 and added.json()["added"] == [1, 2, 3], added.text

    url, started = f"/hiring/openings/{opening['id']}/applicants", time.monotonic()
    while (rows := client.get(url, headers=auth(admin)).json()) and any(r["status"] == "processing" for r in rows):
        assert time.monotonic() - started < 600, rows
        time.sleep(3)
    print(f"ready after {time.monotonic() - started:.0f} s:", [(r["number"], r["total"], r["status"]) for r in rows])
    assert [r["number"] for r in rows] == [1, 3, 2] and {r["status"] for r in rows} == {"ready"}
    for row in rows:
        x = client.get(f"/hiring/applicants/{row['id']}", headers=auth(admin)).json()
        s = x["summary"]
        print(f"applicant {x['number']} by_ai={s['by_ai']}:", s["summary"]["ko"], "| strengths:", [t["ko"] for t in s["strengths"]], "| gaps:", [t["ko"] for t in s["gaps"]])
        print("  questions:", len(x["questions"]), x["questions"][0]["question"]["ko"])
        assert len(x["questions"]) >= 10
        for t in (s["summary"], *s["strengths"], *s["gaps"]):
            assert not mentions_protected(t["ko"]) and not mentions_protected(t["en"]), t
        assert not [p for p in PERSONAL if p in str(x)]


def test_review_of_a_public_repository(client: TestClient) -> None:
    url = os.environ.get("LIVE_PORTFOLIO_URL")
    if not url:
        pytest.skip("LIVE_PORTFOLIO_URL not set")
    signed = analyze(client, {"resume": ("resume.pdf", m.backend_pdf())}, posting_text=m.BACKEND_POSTING, links=url)
    review = signed["report"]["portfolio"]
    print("coverage:", [(c["label"], c["status"], c["reason"]["en"]) for c in review["coverage"]])
    for p in review["projects"]:
        print(p["title"], p["languages"], [(s["id"], s["status"]) for s in p["signals"]])
        for s in p["scores"]:
            print("  ", s["criterion"], s["score"], "ai" if s["by_ai"] else "rule", s["comment"]["en"], [e["ref"] for e in s["evidence"]])
    for title in ("strengths", "improvements", "recommendations"):
        print(title, [x["text"]["en"] for x in review[title]])
    assert review["projects"] and review["by_ai"]
