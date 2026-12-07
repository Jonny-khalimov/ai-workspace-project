"""Live: ONE full hybrid + rerank search on the 취업규칙 fixture, with real Gemini/Groq calls.

Uses free-tier quota (~1 embedding batch for the document, 1 query embedding, 1 rewrite,
1 rerank) AND the local Supabase stack.
Run with:  uv run pytest -m live tests/test_live_search.py
"""

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from tests.fixtures.make_fixtures import make_rules_docx
from tests.test_documents_integration import SignUp, auth, team_of, upload

# Only "live" (not "integration"): `-m integration` must never spend LLM quota.
pytestmark = pytest.mark.live
settings = get_settings()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:  # the REAL gateway from the lifespan (no override)
        yield test_client


def test_hybrid_search_with_rerank_finds_the_bereavement_leave(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    if not settings.gemini_api_key:
        pytest.skip("GEMINI_API_KEY not set")
    user = sign_up("Live Search Corp")
    team_id = team_of(admin_db, user)
    doc = upload(client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    try:
        status = client.get(f"/documents/{doc['id']}", headers=auth(user)).json()
        assert status["embedding_status"] == "done", status

        # A paraphrase: the document says "부모 및 배우자의 사망은 5일의 경조사휴가".
        response = client.post(
            "/search",
            json={"query": "가족이 돌아가시면 휴가 며칠 받아요?", "team_id": str(team_id), "debug": True},
            headers=auth(user),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        for r in body["results"]:
            s = r["scores"]
            print(f"{r['heading_path'][-1]:<16} kw={s['keyword_rank']} vec={s['vector_rank']} "
                  f"rrf={s['rrf']} rerank={s['rerank']} {s['rerank_reason']}")
        print(body["standalone_query"], body["expanded_terms"], body["timings_ms"], body["models"])

        assert body["reranked"] and body["has_relevant_results"], body["warnings"]
        assert body["results"][0]["heading_path"][-1] == "제12조(경조사휴가)"
        assert body["results"][0]["scores"]["rerank"] >= 7
    finally:
        client.delete(f"/documents/{doc['id']}", headers=auth(user))
