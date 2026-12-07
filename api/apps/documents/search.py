"""POST /search: hybrid search over the user's team documents (login required).

Replaces the Step 6 /dev/search/keyword and /dev/search/vector endpoints: `debug=true`
shows everything they showed (Kiwi terms, keyword rank, vector similarity) and more,
and there is only one search code path to maintain and test.
"""

import math
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from core.auth import CurrentUser, get_current_user
from core.db import DbPool, get_pool, user_connection
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.ratelimit import SlidingWindowLimiter
from core.retrieval.query import HistoryMessage
from core.retrieval.search import HybridSearcher, SearchConfig, SearchOptions, SearchResponse, SearchState

router = APIRouter(tags=["search"])

User = Annotated[CurrentUser, Depends(get_current_user)]
Pool = Annotated[DbPool, Depends(get_pool)]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    team_id: UUID | None = None  # omitted = all of the user's teams
    document_ids: list[UUID] | None = Field(default=None, max_length=50)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=20)
    top_k: int = Field(default=5, ge=1, le=20)
    rewrite: bool | None = None  # None = automatic
    rerank: bool = True
    debug: bool = False


@lru_cache
def get_search_state() -> SearchState:
    """One per process: the rewrite and embedding caches survive between requests."""
    return SearchState(get_settings().search_cache_size)


@lru_cache
def get_search_limiter() -> SlidingWindowLimiter:
    return SlidingWindowLimiter(get_settings().search_rate_limit_per_minute, window_s=60.0)


def get_searcher(
    pool: Pool,
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    state: Annotated[SearchState, Depends(get_search_state)],
) -> HybridSearcher:
    return HybridSearcher(pool, gateway, SearchConfig.from_settings(settings), state)


def rate_limit(user: User, limiter: Annotated[SlidingWindowLimiter, Depends(get_search_limiter)]) -> None:
    retry_after = limiter.check(str(user.user_id))
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many searches. Please wait a moment.",
            headers={"Retry-After": str(math.ceil(retry_after))},
        )


@router.post("/search", dependencies=[Depends(rate_limit)])
async def search(
    body: SearchRequest,
    user: User,
    pool: Pool,
    searcher: Annotated[HybridSearcher, Depends(get_searcher)],
) -> SearchResponse:
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select team_id from public.team_members where user_id = auth.uid()")
        my_teams = [row["team_id"] for row in await cur.fetchall()]
    if body.team_id is not None and body.team_id not in my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of this team.")
    if not my_teams:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not a member of any team.")
    team_ids = [body.team_id] if body.team_id else my_teams
    return await searcher.search(
        body.query,
        user.claims,
        team_ids,
        document_ids=body.document_ids,
        history=body.history,
        top_k=body.top_k,
        options=SearchOptions(rewrite=body.rewrite, rerank=body.rerank, debug=body.debug),
    )
