"""Local-only endpoints to CHECK Step 6 (keyword index + embeddings). Not the real search.

Mounted only when ENVIRONMENT=local, login required, and queries run as the user (RLS),
so another team's chunks never show up. Real hybrid search comes in Step 7.
"""

import asyncio
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, user_connection
from core.llm.errors import EmbeddingError
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.retrieval.embedding import to_pgvector
from core.retrieval.korean import to_search_terms, to_tsquery_text, unique_terms

router = APIRouter(prefix="/dev/search", tags=["dev"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]
Q = Annotated[str, Query(min_length=1, max_length=500)]
LIMIT = 5


class SearchHit(BaseModel):
    chunk_id: UUID
    document_title: str
    heading_path: list[str]
    score: float
    preview: str


class KeywordSearchOut(BaseModel):
    query: str
    terms: list[str]  # what Kiwi produced from the query
    tsquery: str
    results: list[SearchHit]


class VectorSearchOut(BaseModel):
    query: str
    model: str
    results: list[SearchHit]


def _hit(row: dict[str, Any]) -> SearchHit:
    return SearchHit(
        chunk_id=row["id"],
        document_title=row["title"],
        heading_path=row["heading_path"],
        score=round(float(row["score"]), 4),
        preview=row["content"][:160].replace("\n", " "),
    )


@router.get("/keyword")
async def keyword_search(team_id: UUID, q: Q, user: User, pool: Pool) -> KeywordSearchOut:
    """Top 5 chunks by ts_rank. Any query term may match (OR); more and rarer matches rank higher."""
    terms = unique_terms(await asyncio.to_thread(to_search_terms, q))
    if not terms:
        return KeywordSearchOut(query=q, terms=[], tsquery="", results=[])
    tsquery = to_tsquery_text(terms)
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select c.id, d.title, c.heading_path, c.content, ts_rank(c.tsv, query) as score
            from public.chunks c
            join public.documents d on d.id = c.document_id,
                 to_tsquery('simple', %(tsquery)s) as query
            where c.team_id = %(team_id)s and c.tsv @@ query
            order by score desc, c.chunk_index
            limit %(limit)s
            """,
            {"tsquery": tsquery, "team_id": team_id, "limit": LIMIT},
        )
        rows = await cur.fetchall()
    return KeywordSearchOut(query=q, terms=terms, tsquery=tsquery, results=[_hit(r) for r in rows])


@router.get("/vector")
async def vector_search(
    team_id: UUID, q: Q, user: User, pool: Pool, gateway: Annotated[LLMGateway, Depends(get_llm_gateway)]
) -> VectorSearchOut:
    """Embed the query (task type "query") and return the 5 nearest chunks by cosine similarity."""
    try:
        result = await gateway.embed([q], task="query")
    except EmbeddingError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"Could not embed the query: {err}") from err
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute(
            """
            select c.id, d.title, c.heading_path, c.content,
                   1 - (c.embedding <=> %(vector)s::extensions.vector) as score
            from public.chunks c
            join public.documents d on d.id = c.document_id
            where c.team_id = %(team_id)s and c.embedding is not null
            order by c.embedding <=> %(vector)s::extensions.vector
            limit %(limit)s
            """,
            {"vector": to_pgvector(result.vectors[0]), "team_id": team_id, "limit": LIMIT},
        )
        rows = await cur.fetchall()
    return VectorSearchOut(query=q, model=result.model, results=[_hit(r) for r in rows])
