"""Live: real Gemini embeddings for the 취업규칙 fixture (uses free-tier quota: ~20 texts).

Run with:  uv run pytest -m live tests/retrieval
No database: vectors are compared in Python (they are normalized, so cosine = dot product).
"""

from pathlib import Path

import pytest

from app.config import get_settings
from core.ingestion.chunking import build_embedding_text, chunk_document
from core.ingestion.registry import parse_document
from core.llm.gateway import LLMGateway

pytestmark = [pytest.mark.live, pytest.mark.anyio]
settings = get_settings()
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "취업규칙-generated.docx"


async def test_vector_search_finds_the_annual_leave_article() -> None:
    if not settings.gemini_api_key:
        pytest.skip("GEMINI_API_KEY not set")
    chunks = chunk_document(parse_document(FIXTURE.read_bytes(), "docx", "취업규칙"))
    gateway = LLMGateway.from_settings(settings)
    try:
        docs = await gateway.embed([build_embedding_text(c) for c in chunks], task="document")
        query = await gateway.embed(["휴가는 1년에 며칠 받을 수 있나요?"], task="query")
    finally:
        await gateway.aclose()

    assert docs.dim == settings.embedding_dim and len(docs.vectors) == len(chunks)
    q = query.vectors[0]
    scores = sorted(
        ((sum(a * b for a, b in zip(q, v, strict=True)), c) for v, c in zip(docs.vectors, chunks, strict=True)),
        key=lambda pair: pair[0],
        reverse=True,
    )
    for score, chunk in scores[:5]:
        print(f"{score:.4f}  {' > '.join(chunk.heading_path)}")
    top3 = [chunk.heading_path[-1] for _, chunk in scores[:3]]
    assert "제10조(연차휴가)" in top3
