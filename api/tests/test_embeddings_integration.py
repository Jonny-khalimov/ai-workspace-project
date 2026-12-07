"""Step 6 end to end against the local Supabase stack: keyword index, embedding pipeline,
partial readiness, embedding cache, resume, reembed. Embeddings use a FAKE provider.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow, dict_row

from app.config import get_settings
from app.main import app
from apps.documents.embedding import QUOTA_MESSAGE, embed_document
from core.llm.gateway import LLMGateway, get_llm_gateway
from scripts.reembed import find_stale_documents
from tests.fixtures.make_fixtures import make_rules_docx
from tests.retrieval.fakes import FakeEmbedProvider, make_embed_gateway
from tests.test_documents_integration import SignUp, auth, team_of, upload

pytestmark = pytest.mark.integration
settings = get_settings()


@dataclass
class Harness:
    client: TestClient
    gateway: LLMGateway
    provider: FakeEmbedProvider

    def use(self, provider: FakeEmbedProvider, batch_size: int = 100) -> None:
        """Swap the embedding provider for the next requests (e.g. quota back)."""
        self.provider = provider
        self.gateway, _ = make_embed_gateway(provider, dim=settings.embedding_dim, batch_size=batch_size)


@pytest.fixture
def harness() -> Iterator[Harness]:
    provider = FakeEmbedProvider()
    gateway, _ = make_embed_gateway(provider, dim=settings.embedding_dim)
    with TestClient(app) as client:
        h = Harness(client, gateway, provider)
        app.dependency_overrides[get_llm_gateway] = lambda: h.gateway
        try:
            yield h
        finally:
            app.dependency_overrides.pop(get_llm_gateway, None)


@pytest.fixture
def docs(harness: Harness) -> Iterator[list[tuple[Any, str]]]:
    created: list[tuple[Any, str]] = []
    yield created
    for user, document_id in created:
        harness.client.delete(f"/documents/{document_id}", headers=auth(user))


def get_doc(h: Harness, user: Any, document_id: str) -> dict[str, Any]:
    doc: dict[str, Any] = h.client.get(f"/documents/{document_id}", headers=auth(user)).json()
    return doc


def keyword(h: Harness, user: Any, team_id: UUID, q: str) -> dict[str, Any]:
    """Keyword side of POST /search (debug): the Kiwi terms and the chunks in keyword-rank order."""
    response = h.client.post(
        "/search",
        json={"query": q, "team_id": str(team_id), "rewrite": False, "rerank": False, "debug": True, "top_k": 20},
        headers=auth(user),
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    hits = [r for r in body["results"] if r["scores"]["keyword_rank"] is not None]
    return {"terms": body["debug"]["keyword_terms"], "results": sorted(hits, key=lambda r: r["scores"]["keyword_rank"])}


def test_every_chunk_gets_keywords_and_search_finds_the_article(
    harness: Harness, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], docs: list[Any]
) -> None:
    user, intruder = sign_up("Rules Corp"), sign_up("Other Corp")
    team_id = team_of(admin_db, user)
    doc = upload(harness.client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    docs.append((user, doc["id"]))

    rows = admin_db.execute(
        "select content_morphs, tsv::text as tsv from public.chunks where document_id = %s", (doc["id"],)
    ).fetchall()
    assert rows and all(r["content_morphs"] and r["tsv"] for r in rows)

    found = keyword(harness, user, team_id, "연차")
    assert found["terms"] == ["연차"]
    assert found["results"][0]["heading_path"][-1] == "제10조(연차휴가)"

    article = keyword(harness, user, team_id, "제12조")
    assert article["results"][0]["heading_path"][-1] == "제12조(경조사휴가)"

    # Another company asking about this team's id: rejected before any search runs.
    response = harness.client.post("/search", json={"query": "연차", "team_id": str(team_id)}, headers=auth(intruder))
    assert response.status_code == 403


def test_ready_before_embedding_then_quota_gives_partial_and_retry_finishes(
    harness: Harness, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], docs: list[Any]
) -> None:
    user = sign_up("Quota Corp")
    team_id = team_of(admin_db, user)
    seen: list[dict[str, Any]] = []

    def record_status() -> None:  # what the document looks like while embedding runs
        row = admin_db.execute(
            "select status, embedding_status from public.documents where team_id = %s", (team_id,)
        ).fetchone()
        seen.append(dict(row) if row else {})

    harness.use(FakeEmbedProvider(fail_from=2, on_call=record_status), batch_size=5)
    doc = upload(harness.client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    docs.append((user, doc["id"]))

    # Embedding started only AFTER the document was ready (keyword search already works).
    assert seen[0] == {"status": "ready", "embedding_status": "embedding"}
    doc = get_doc(harness, user, doc["id"])
    assert doc["status"] == "ready"  # still usable
    assert doc["embedding_status"] == "partial" and doc["embedded_chunks"] == 5
    assert doc["embedding_error"] == QUOTA_MESSAGE
    assert keyword(harness, user, team_id, "연차")["results"]
    saved = admin_db.execute(
        "select count(*) as n from public.chunks where document_id = %s and embedding is not null", (doc["id"],)
    ).fetchone()
    assert saved is not None and saved["n"] == 5  # batch 1 stays saved

    # Quota is back: "Retry indexing" embeds only the missing chunks.
    healthy = FakeEmbedProvider()
    harness.use(healthy)
    response = harness.client.post(f"/documents/{doc['id']}/embed", headers=auth(user))
    assert response.status_code == 202, response.text
    doc = get_doc(harness, user, doc["id"])
    assert doc["embedding_status"] == "done" and doc["embedded_chunks"] == doc["chunk_count"]
    assert sum(healthy.batches) == doc["chunk_count"] - 5


def test_nothing_embedded_gives_failed_but_document_stays_ready(
    harness: Harness, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], docs: list[Any]
) -> None:
    user = sign_up("Fail Corp")
    team_id = team_of(admin_db, user)
    harness.use(FakeEmbedProvider(fail_from=1))
    doc = upload(harness.client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    docs.append((user, doc["id"]))
    doc = get_doc(harness, user, doc["id"])
    assert doc["status"] == "ready"
    assert doc["embedding_status"] == "failed" and doc["embedded_chunks"] == 0 and doc["embedding_error"]


def test_reprocess_reuses_unchanged_embeddings(
    harness: Harness,
    sign_up: SignUp,
    admin_db: psycopg.Connection[DictRow],
    docs: list[Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = sign_up("Cache Corp")
    team_id = team_of(admin_db, user)
    doc = upload(harness.client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    docs.append((user, doc["id"]))
    first = sum(harness.provider.batches)
    assert first == get_doc(harness, user, doc["id"])["chunk_count"]
    before = admin_db.execute(
        "select chunk_index, embedding::text as v from public.chunks where document_id = %s order by 1", (doc["id"],)
    ).fetchall()

    with caplog.at_level(logging.INFO, logger="apps.documents.processing"):
        assert harness.client.post(f"/documents/{doc['id']}/reprocess", headers=auth(user)).status_code == 202

    assert sum(harness.provider.batches) == first  # nothing sent to the provider again
    assert f"reused={first} to_embed=0" in caplog.text
    doc = get_doc(harness, user, doc["id"])
    assert doc["embedding_status"] == "done" and doc["embedded_chunks"] == first
    after = admin_db.execute(
        "select chunk_index, embedding::text as v from public.chunks where document_id = %s order by 1", (doc["id"],)
    ).fetchall()
    assert after == before  # same vectors, copied over


@pytest.mark.anyio
async def test_reembed_detects_model_mismatch_and_missing(
    harness: Harness, sign_up: SignUp, admin_db: psycopg.Connection[DictRow], docs: list[Any]
) -> None:
    user = sign_up("Reembed Corp")
    team_id = team_of(admin_db, user)
    doc = upload(harness.client, user, team_id, "취업규칙.docx", make_rules_docx()).json()
    docs.append((user, doc["id"]))
    model = harness.gateway.embedding.model if harness.gateway.embedding else ""
    admin_db.execute(
        "update public.chunks set metadata = metadata || '{\"embedding_model\": \"old-model\"}' "
        "where document_id = %s and chunk_index < 3",
        (doc["id"],),
    )
    admin_db.execute(
        "update public.chunks set embedding = null where document_id = %s and chunk_index between 3 and 4", (doc["id"],)
    )

    async with await psycopg.AsyncConnection.connect(settings.database_url, row_factory=dict_row) as conn:
        await conn.set_autocommit(True)
        stale = await find_stale_documents(conn, model, team_id)
        assert [(str(d["id"]), d["other_model"], d["missing"]) for d in stale] == [(doc["id"], 3, 2)]

        @asynccontextmanager
        async def connect() -> AsyncIterator[psycopg.AsyncConnection[DictRow]]:
            async with conn.transaction():
                yield conn

        healthy = FakeEmbedProvider()
        harness.use(healthy)
        result = await embed_document(UUID(doc["id"]), connect, harness.gateway)
        assert result is not None and result.embedded == 5 and sum(healthy.batches) == 5
        assert await find_stale_documents(conn, model, team_id) == []
