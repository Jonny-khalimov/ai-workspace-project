"""search_documents: the Step 7 hybrid search, as a tool. Runs AS THE USER with their teams."""

from dataclasses import replace
from uuid import UUID

from pydantic import BaseModel, Field

from core.agents.tools.base import Tool, ToolContext, ToolOutput, ko_en
from core.rag.prompt import PromptSource, format_source
from core.rag.service import source_from_result
from core.retrieval.search import SearchOptions, SearchResponse


class SearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=300, description="검색어 (자연어 질문도 가능)")
    document_ids: list[UUID] = Field(
        default_factory=list, max_length=10, description="이 문서들 안에서만 검색 (비우면 모든 문서)"
    )


def resolve_documents(ctx: ToolContext, document_ids: list[UUID]) -> list[UUID] | None:
    """Explicit ids must be documents the user can see; none = the chat's scope (or all)."""
    if document_ids:
        return [ctx.document(d).id for d in document_ids]
    return ctx.scope_document_ids or None


def numbered_sources(ctx: ToolContext, response: SearchResponse, top_k: int) -> list[PromptSource]:
    """Search results as sources numbered after the ones the run already has. Every result the
    model will read is noted for the run's injection risk (Step 11)."""
    results = response.results[:top_k]
    for r in results:
        ctx.note_chunk(r.chunk_id, r.document_title, flagged=r.injection_flagged, unscanned=not r.injection_scanned)
    return [
        replace(source_from_result(ctx.source_offset + i, r), n=ctx.source_offset + i)
        for i, r in enumerate(results, start=1)
    ]


async def run_search(ctx: ToolContext, args: SearchArgs) -> ToolOutput:
    documents = resolve_documents(ctx, args.document_ids)
    response = await ctx.searcher.search(
        args.query, ctx.claims, ctx.team_ids, document_ids=documents, top_k=ctx.config.search_top_k,
        options=SearchOptions(include_private=ctx.include_private)
    )
    if not response.results or not response.has_relevant_results:
        return ToolOutput(
            content=f"'{args.query}'에 대한 관련 내용을 문서에서 찾지 못했습니다.",
            summary=ko_en(ctx, "관련 내용 없음", "nothing relevant found"),
        )
    sources = numbered_sources(ctx, response, ctx.config.search_top_k)
    blocks = "\n\n".join(format_source(s) for s in sources)
    return ToolOutput(
        content=f"검색 결과 ({len(sources)}개 출처):\n{blocks}",
        summary=ko_en(ctx, f"출처 {len(sources)}개 찾음", f"found {len(sources)} sources"),
        sources=sources,
    )


def _label(ctx: ToolContext, args: SearchArgs) -> str:
    return ko_en(ctx, f"🔍 문서 검색 중: {args.query}", f"🔍 Searching documents: {args.query}")


SEARCH_TOOL = Tool(
    name="search_documents",
    description=(
        "회사 문서에서 질문과 관련된 구절을 찾습니다. 번호가 붙은 출처(<source id=\"n\">)를 돌려줍니다. "
        "특정 사실이나 조항을 찾을 때 사용하세요."
    ),
    args=SearchArgs,
    kind="read",
    label=_label,
    run=run_search,
)
