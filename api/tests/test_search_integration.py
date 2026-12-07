"""Step 7 search against the local Supabase stack: permissions, filtered vector search,
special characters, team checks. Embeddings are FAKE (deterministic, no quota) and
rewrite/rerank are off, so these tests use no LLM at all.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from core.db import create_pool, user_connection
from core.llm.gateway import get_llm_gateway
from core.retrieval.embedding import to_pgvector
from core.retrieval.korean import to_content_morphs
from core.retrieval.search import keyword_search, vector_search
from tests.conftest import SignedUpUser
from tests.retrieval.fakes import FakeEmbedProvider, fake_vector, make_embed_gateway
from tests.test_documents_integration import SignUp, auth, team_of

pytestmark = pytest.mark.integration
settings = get_settings()
DIM = settings.embedding_dim
QUERY = "연차휴가는 며칠인가요?"


@pytest.fixture
def client() -> Iterator[TestClient]:
    gateway, _ = make_embed_gateway(FakeEmbedProvider(), dim=DIM)
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_llm_gateway, None)


def org_of(admin_db: psycopg.Connection[DictRow], team_id: UUID) -> UUID:
    row = admin_db.execute("select org_id from public.teams where id = %s", (team_id,)).fetchone()
    assert row is not None
    org_id: UUID = row["org_id"]
    return org_id


def add_document(admin_db: psycopg.Connection[DictRow], team_id: UUID, title: str) -> UUID:
    """A ready document, inserted directly (as superuser) so tests control every chunk."""
    row = admin_db.execute(
        "insert into public.documents (org_id, team_id, title, status) values (%s, %s, %s, 'ready') returning id",
        (org_of(admin_db, team_id), team_id, title),
    ).fetchone()
    assert row is not None
    document_id: UUID = row["id"]
    return document_id


def add_chunk(
    admin_db: psycopg.Connection[DictRow], document_id: UUID, index: int, content: str, vector: list[float], heading: str
) -> UUID:
    row = admin_db.execute(
        """
        insert into public.chunks (document_id, org_id, team_id, content, content_morphs, embedding,
                                   chunk_index, heading_path)
        select d.id, d.org_id, d.team_id, %s, %s, %s::extensions.vector, %s, %s
        from public.documents d where d.id = %s
        returning id
        """,
        (content, to_content_morphs(content), to_pgvector(vector), index, ["취업규칙", heading], document_id),
    ).fetchone()
    assert row is not None
    chunk_id: UUID = row["id"]
    return chunk_id


def search(client: TestClient, user: SignedUpUser, **body: Any) -> Any:
    payload = {"query": QUERY, "rewrite": False, "rerank": False, **body}
    return client.post("/search", json=payload, headers=auth(user))


def test_other_teams_never_appear_even_as_the_closest_vector(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user, outsider = sign_up("Mine Corp"), sign_up("Other Corp")
    my_team, outsider_team = team_of(admin_db, user), team_of(admin_db, outsider)
    # A second team in MY company that I am also a member of: RLS lets me read it, so only
    # the team filter inside the SQL keeps it out of a search for my_team.
    sales = admin_db.execute(
        "insert into public.teams (org_id, name) values (%s, 'Sales') returning id", (org_of(admin_db, my_team),)
    ).fetchone()
    assert sales is not None
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (sales["id"], user.user_id))

    closest = fake_vector(QUERY, DIM)  # exactly the query's fake embedding: distance 0
    mine = add_document(admin_db, my_team, "내 취업규칙")
    my_chunks = {add_chunk(admin_db, mine, i, f"제{i + 1}조 연차휴가 {i}", fake_vector(f"mine {i}", DIM), f"제{i + 1}조")
                 for i in range(3)}
    for team in (outsider_team, sales["id"]):
        doc = add_document(admin_db, team, "남의 취업규칙")
        add_chunk(admin_db, doc, 0, "연차휴가는 15일이다. 연차휴가 연차휴가", closest, "제10조(연차휴가)")

    response = search(client, user, team_id=str(my_team), top_k=10, debug=True)
    assert response.status_code == 200, response.text
    body = response.json()
    found = {UUID(r["chunk_id"]) for r in body["results"]}
    assert found == my_chunks  # keyword AND vector matches from other teams are gone
    assert {UUID(r["document_id"]) for r in body["debug"]["candidates"]} == {mine}

    # All my teams (no team_id): Sales is mine too, so now it may appear; Other Corp never.
    everything = search(client, user, top_k=10).json()
    titles = {r["document_title"] for r in everything["results"]}
    assert titles == {"내 취업규칙", "남의 취업규칙"}
    other_corp_docs = admin_db.execute("select id from public.documents where team_id = %s", (outsider_team,)).fetchall()
    assert not {r["id"] for r in other_corp_docs} & {UUID(r["document_id"]) for r in everything["results"]}


@pytest.mark.anyio
async def test_filtered_vector_search_still_returns_top_k(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    """My team: 6 chunks, all FAR from the query. Another company: 2,000 chunks, all NEAR it.

    With the HNSW index, a plain scan only looks at the ~40-200 nearest vectors (all from
    the other company), and the team filter then removes every one of them: 0 rows.
    The iterative scan keeps going until enough rows pass the filter.
    """
    user, other = sign_up("Small Team Corp"), sign_up("Big Data Corp")
    my_team, big_team = team_of(admin_db, user), team_of(admin_db, other)
    query_vector = fake_vector("filtered vector query", DIM)
    mine = add_document(admin_db, my_team, "작은 문서")
    for i in range(6):
        far = [-x for x in fake_vector(f"far {i}", DIM)]
        add_chunk(admin_db, mine, i, f"내 청크 {i}", far, f"제{i + 1}조")
    big = add_document(admin_db, big_team, "큰 문서")
    # 2,000 vectors = the query + a little noise (generated inside Postgres, fast).
    admin_db.execute(
        """
        insert into public.chunks (document_id, org_id, team_id, content, chunk_index, embedding)
        select d.id, d.org_id, d.team_id, 'filler ' || g, g,
               (select array_agg(q.x + (random()::real - 0.5) * 0.05 order by q.i)
                from unnest(%s::real[]) with ordinality as q(x, i) where g > 0)::extensions.vector
        from public.documents d, generate_series(1, 2000) as g
        where d.id = %s
        """,
        (query_vector, big),
    )
    admin_db.execute("analyze public.chunks")

    pool = create_pool(settings.database_url)
    await pool.open()
    try:
        async def run(scan: str) -> tuple[list[Any], str]:
            async with user_connection(pool, user.claims) as conn:
                # Force the planner onto the HNSW index (on a table this small it might
                # otherwise sort exactly, which hides the problem we are testing).
                for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
                    await conn.execute(f"set local {setting} = off")
                found = await vector_search(conn, query_vector, [my_team], None, 5, scan)  # type: ignore[arg-type]
                plan = await conn.execute(
                    "explain select id from public.chunks c where c.team_id = any(%s::uuid[]) "
                    "order by c.embedding <=> %s::extensions.vector limit 5",
                    ([my_team], to_pgvector(query_vector)),
                )
                text = "\n".join(str(row["QUERY PLAN"]) for row in await plan.fetchall())
            return found, text

        bigger_ef, plan = await run("ef_search")  # ef_search=200 is still < 2,000 foreign rows
        assert "chunks_embedding_hnsw_idx" in plan
        assert len(bigger_ef) < 5

        iterative, _ = await run("iterative_scan")
        print(f"HNSW + team filter: ef_search=200 -> {len(bigger_ef)} rows, iterative scan -> {len(iterative)} rows")
        assert len(iterative) == 5
        assert all(c.document_id == mine for c in iterative)
    finally:
        await pool.close()

    # Through the API too (whatever plan Postgres picks): 5 results, all mine.
    response = search(client, user, query="filtered vector query", team_id=str(my_team), top_k=5)
    assert response.status_code == 200, response.text
    assert [r["document_title"] for r in response.json()["results"]] == ["작은 문서"] * 5


@pytest.mark.anyio
async def test_keyword_search_with_special_characters(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Quotes Corp")
    team = team_of(admin_db, user)
    doc = add_document(admin_db, team, "규칙")
    add_chunk(admin_db, doc, 0, "제10조(연차휴가) 연차휴가는 15일이다.", fake_vector("x", DIM), "제10조(연차휴가)")

    for query in ["연차' & | ! : ( ) 휴가", "'; drop table public.chunks; --", "!!!", "제10조:* | (연차)", "o'neil & c++"]:
        response = search(client, user, query=query, team_id=str(team))
        assert response.status_code == 200, (query, response.text)
    hit = search(client, user, query="연차' & | ! : ( ) 휴가", team_id=str(team), debug=True).json()
    assert hit["results"][0]["heading_path"][-1] == "제10조(연차휴가)"
    assert hit["results"][0]["scores"]["keyword_rank"] == 1

    # Even raw terms with tsquery operators (skipping safe_term) cannot break the SQL:
    # each term is quoted by Postgres before the tsquery is parsed.
    pool = create_pool(settings.database_url)
    await pool.open()
    try:
        async with user_connection(pool, user.claims) as conn:
            found = await keyword_search(conn, ["연차'", "a&b", "x|y", "!", ":*", "(휴가)", "it's"], [team], None, 5)
        assert found and found[0].heading_path[-1] == "제10조(연차휴가)"
    finally:
        await pool.close()


def test_search_rejects_a_team_the_user_is_not_in(
    client: TestClient, sign_up: SignUp, admin_db: psycopg.Connection[DictRow]
) -> None:
    user, other = sign_up("Asker Corp"), sign_up("Secret Corp")
    response = search(client, user, team_id=str(team_of(admin_db, other)))
    assert response.status_code == 403
    assert client.post("/search", json={"query": "연차"}).status_code == 401  # login required
