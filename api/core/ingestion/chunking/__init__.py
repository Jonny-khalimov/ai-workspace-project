"""Smart chunking (shared core): ParsedDocument -> chunks ready for embedding and search."""

from core.ingestion.chunking.chunker import chunk_document
from core.ingestion.chunking.models import Chunk, ChunkSettings, build_embedding_text
from core.tokens import estimate_tokens

__all__ = ["Chunk", "ChunkSettings", "build_embedding_text", "chunk_document", "estimate_tokens"]
