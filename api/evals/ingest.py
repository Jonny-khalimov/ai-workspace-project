"""Put the demo corpus into an eval team with ONE ingestion config.

Same building blocks as the app's pipeline (parse -> chunk -> Kiwi keywords -> embed), but
without Storage and background jobs, and with the settings an experiment varies:
chunk sizes, merging small articles, the contextual header in the embedding text, and the
embedding model. Embeddings go through the eval gateway, so they are cached per text.

The corpus is our own trusted demo data, so chunks are stored as "injection scan done, not
flagged" (the Prompt Guard scan is evaluated separately in Step 11's red-team set).
"""

import asyncio
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbPool
from core.ingestion.chunking import Chunk, ChunkSettings, build_embedding_text, chunk_document
from core.ingestion.models import FileType, ParsedDocument
from core.ingestion.registry import parse_document
from core.llm.gateway import LLMGateway
from core.retrieval.embedding import to_pgvector
from core.retrieval.korean import to_content_morphs
from core.tokens import estimate_tokens
from evals.config import IngestionConfig

CORPUS = Path(__file__).resolve().parent / "corpus"


@dataclass(frozen=True)
class CorpusDocument:
    title: str
    file: str
    file_type: FileType


@dataclass
class ChunkedDocument:
    doc: CorpusDocument
    parsed: ParsedDocument
    chunks: list[Chunk]


def corpus_documents() -> list[CorpusDocument]:
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    return [CorpusDocument(d["title"], d["file"], d["type"]) for d in manifest["documents"]]


@cache
def parse_corpus_file(file: str, file_type: FileType, title: str) -> ParsedDocument:
    """Parsed once per process (parsing does not depend on any experiment setting)."""
    return parse_document((CORPUS / "files" / file).read_bytes(), file_type, title)


def chunk_settings(ing: IngestionConfig) -> ChunkSettings:
    return ChunkSettings(
        target_chars=ing.chunk_target_chars,
        max_chars=ing.chunk_max_chars,
        min_chars=ing.chunk_min_chars,
        overlap_sentences=ing.chunk_overlap_sentences,
        merge_small_articles=ing.merge_small_articles,
    )


def chunk_corpus(ing: IngestionConfig) -> list[ChunkedDocument]:
    settings = chunk_settings(ing)
    out = []
    for doc in corpus_documents():
        parsed = parse_corpus_file(doc.file, doc.file_type, doc.title)
        out.append(ChunkedDocument(doc, parsed, chunk_document(parsed, settings)))
    return out


def embedding_text(chunk: Chunk, contextual_header: bool) -> str:
    """With the header (the app's default): "[title > 제3장 > 제10조]\\n" + content.
    Without: the table caption (if any) + content only."""
    if contextual_header:
        return build_embedding_text(chunk)
    return "\n".join(part for part in (chunk.context, chunk.content) if part)


def embedding_texts(ing: IngestionConfig) -> list[str]:
    """Every text this ingestion embeds (used by --dry-run to count calls and cache hits)."""
    return [embedding_text(c, ing.contextual_header) for d in chunk_corpus(ing) for c in d.chunks]


@dataclass
class IngestStats:
    documents: int
    chunks: int
    embedded: int
    tokens: int


async def ingest(pool: DbPool, gateway: LLMGateway, org_id: UUID, team_id: UUID, user_id: UUID,
                 ing: IngestionConfig, docs: list[ChunkedDocument] | None = None) -> IngestStats:
    """`docs`: already chunked documents (default: the whole demo corpus)."""
    docs = docs if docs is not None else await asyncio.to_thread(chunk_corpus, ing)
    texts = [embedding_text(c, ing.contextual_header) for d in docs for c in d.chunks]
    vectors: list[list[float]] = []
    for batch in gateway.embed_batches(texts):  # batches fit the per-minute token limit
        vectors.extend((await gateway.embed(batch, task="document")).vectors)
    model = gateway.embedding.model if gateway.embedding else ""

    position = 0
    async with pool.connection() as conn, conn.transaction():  # superuser: eval setup only
        for d in docs:
            cur = await conn.execute(
                """
                insert into public.documents
                  (org_id, team_id, title, file_type, status, page_count, chunk_count, uploaded_by,
                   embedding_status, embedded_chunks, injection_scan_status)
                values (%s, %s, %s, %s, 'ready', %s, %s, %s, 'done', %s, 'done') returning id
                """,
                (org_id, team_id, d.doc.title, d.doc.file_type, d.parsed.page_count, len(d.chunks), user_id,
                 len(d.chunks)),
            )
            row = await cur.fetchone()
            assert row is not None
            morphs = await asyncio.to_thread(lambda d=d: [to_content_morphs(build_embedding_text(c)) for c in d.chunks])
            rows = []
            for c, m in zip(d.chunks, morphs, strict=True):
                rows.append((
                    row["id"], org_id, team_id, c.content, c.chunk_type, c.heading_path,
                    c.heading_path[-1] if c.heading_path else None, c.page_start, c.page_end, c.chunk_index,
                    c.char_count, c.token_estimate, m,
                    Jsonb({"block_orders": c.block_orders, "overlap_chars": c.overlap_chars, "context": c.context,
                           "embedding_model": model, "embedding_dim": len(vectors[position]),
                           "injection_scan": "done", "injection_flagged": False}),
                    to_pgvector(vectors[position]),
                ))
                position += 1
            async with conn.cursor() as cur2:
                await cur2.executemany(
                    """
                    insert into public.chunks
                      (document_id, org_id, team_id, content, chunk_type, heading_path, section_title,
                       page_start, page_end, chunk_index, char_count, token_estimate, content_morphs, metadata, embedding)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::extensions.vector)
                    """,
                    rows,
                )
    return IngestStats(documents=len(docs), chunks=len(texts), embedded=len(vectors),
                       tokens=sum(estimate_tokens(t) for t in texts))
