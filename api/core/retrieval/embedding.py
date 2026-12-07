"""Embedding helpers (shared core): batch loop, text hash, cache matching.

No database code here: the caller passes a `save` function. That keeps this logic
testable offline, and the documents app (or a meetings app later) decides how to store.
"""

import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.llm.errors import EmbeddingError
from core.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmbedItem:
    id: Any  # the chunk id (opaque here)
    text: str  # EXACTLY the text to embed (build_embedding_text(chunk))


@dataclass(frozen=True)
class Embedded:
    item: EmbedItem
    vector: list[float]
    metadata: dict[str, Any]  # goes into chunks.metadata


@dataclass(frozen=True)
class EmbedRunResult:
    embedded: int  # vectors saved in this run
    remaining: int  # items still without a vector (0 = finished)
    error: EmbeddingError | None = None


type SaveBatch = Callable[[list[Embedded]], Awaitable[None]]


def text_hash(text: str) -> str:
    """sha256 of the exact embedded text. Same hash = same input = the old vector is still right."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def embedding_metadata(text: str, model: str, dim: int) -> dict[str, Any]:
    return {
        "embedding_model": model,
        "embedding_dim": dim,
        "embedded_at": datetime.now(UTC).isoformat(),
        "embedding_text_hash": text_hash(text),
    }


def needs_embedding(has_embedding: bool, metadata: Mapping[str, Any], model: str) -> bool:
    """A chunk needs (re-)embedding if it has no vector, or its vector came from another model
    (vectors from different models live in different spaces and must never be mixed)."""
    return not has_embedding or metadata.get("embedding_model") != model


async def embed_in_batches(items: Sequence[EmbedItem], gateway: LLMGateway, save: SaveBatch) -> EmbedRunResult:
    """Embed `items` batch by batch and SAVE after every batch.

    Batches come from the gateway (<= 100 texts and <= the model's tokens-per-minute),
    and the gateway waits when this minute's token budget is full. If a batch fails
    (quota, timeout), everything saved so far stays; running again with the items that
    still have no vector continues from there (resumable).
    """
    done = 0
    position = 0
    for batch_texts in gateway.embed_batches([item.text for item in items]):
        batch = items[position : position + len(batch_texts)]
        try:
            result = await gateway.embed(batch_texts, task="document")
        except EmbeddingError as err:
            logger.warning("embedding_stopped embedded=%d remaining=%d quota=%s", done, len(items) - done, err.quota)
            return EmbedRunResult(embedded=done, remaining=len(items) - done, error=err)
        await save(
            [
                Embedded(item, vector, embedding_metadata(item.text, result.model, result.dim))
                for item, vector in zip(batch, result.vectors, strict=True)
            ]
        )
        position += len(batch_texts)
        done += len(batch)
    return EmbedRunResult(embedded=done, remaining=0)


@dataclass(frozen=True)
class CachedEmbedding:
    vector: str  # pgvector text form "[0.1,0.2,...]", copied as is
    metadata: dict[str, Any]


def match_cached(
    new_texts: Sequence[str], cache: Mapping[str, CachedEmbedding]
) -> list[CachedEmbedding | None]:
    """For each new chunk text: the old embedding with the same text hash, or None.

    `cache` must only hold embeddings from the CURRENT model (keyed by embedding_text_hash).
    """
    return [cache.get(text_hash(text)) for text in new_texts]


def to_pgvector(vector: Sequence[float]) -> str:
    """pgvector's text input format. Cast with ::extensions.vector in SQL."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"
