"""Embedding logic with a FAKE provider: offline, instant (fake clock), no quota used."""

import math

import pytest

from core.retrieval.embedding import (
    CachedEmbedding,
    EmbedItem,
    Embedded,
    embed_in_batches,
    match_cached,
    needs_embedding,
    text_hash,
    to_pgvector,
)
from tests.retrieval.fakes import FakeEmbedProvider, make_embed_gateway

pytestmark = pytest.mark.anyio


class MemoryStore:
    """Stands in for the chunks table: id -> (vector, metadata)."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[list[float], dict[str, object]]] = {}
        self.saves: list[int] = []

    async def save(self, batch: list[Embedded]) -> None:
        self.saves.append(len(batch))
        for e in batch:
            self.rows[e.item.id] = (e.vector, e.metadata)


def items(n: int, chars: int = 400) -> list[EmbedItem]:
    # "가" = 1 token in our estimate, so each text is `chars` tokens.
    return [EmbedItem(f"c{i}", f"{i}" + "가" * (chars - 1)) for i in range(n)]


async def test_batches_respect_the_tpm_budget() -> None:
    provider = FakeEmbedProvider()
    gateway, clock = make_embed_gateway(provider, tpm=1000)
    store = MemoryStore()

    result = await embed_in_batches(items(5), gateway, store.save)  # ~400 tokens each

    assert result.embedded == 5 and result.remaining == 0 and result.error is None
    assert provider.batches == [2, 2, 1]  # 3 texts (~1200 tokens) would not fit in 1000 TPM
    assert clock.sleeps == [60.0, 60.0]  # each later batch waits for the next minute's budget
    assert store.saves == [2, 2, 1]  # saved after EVERY batch, not at the end


async def test_batch_size_limit() -> None:
    provider = FakeEmbedProvider()
    gateway, _ = make_embed_gateway(provider, batch_size=3)
    await embed_in_batches(items(7, chars=10), gateway, MemoryStore().save)
    assert provider.batches == [3, 3, 1]


async def test_vectors_saved_with_metadata() -> None:
    gateway, _ = make_embed_gateway(FakeEmbedProvider(), model="fake-embed", dim=8)
    store = MemoryStore()
    chunk = EmbedItem("c1", "[취업규칙 > 제10조(연차휴가)]\n15일의 유급휴가를 준다.")

    await embed_in_batches([chunk], gateway, store.save)

    vector, metadata = store.rows["c1"]
    assert len(vector) == 8 and math.isclose(sum(x * x for x in vector), 1.0)  # normalized
    assert metadata["embedding_model"] == "fake-embed" and metadata["embedding_dim"] == 8
    assert metadata["embedding_text_hash"] == text_hash(chunk.text)
    assert isinstance(metadata["embedded_at"], str)


async def test_failure_halfway_keeps_saved_vectors_and_rerun_finishes_the_rest() -> None:
    work = items(5)
    store = MemoryStore()
    failing = FakeEmbedProvider(fail_from=2)  # batch 1 works, batch 2 hits the quota
    gateway, _ = make_embed_gateway(failing, tpm=1000)

    first = await embed_in_batches(work, gateway, store.save)

    assert first.embedded == 2 and first.remaining == 3
    assert first.error is not None and first.error.quota  # 429 -> "paused", not "broken"
    assert set(store.rows) == {"c0", "c1"}  # batch 1 is saved and stays

    # Later: quota is back. Only the items WITHOUT a vector are sent again.
    healthy = FakeEmbedProvider()
    gateway2, _ = make_embed_gateway(healthy, tpm=1000)
    todo = [i for i in work if i.id not in store.rows]
    second = await embed_in_batches(todo, gateway2, store.save)

    assert second.embedded == 3 and second.remaining == 0
    assert sum(healthy.batches) == 3  # nothing embedded twice
    assert set(store.rows) == {f"c{i}" for i in range(5)}


def test_cache_reuses_unchanged_chunks_only() -> None:
    old_text, changed_text = "[규칙 > 제1조]\n그대로인 문장.", "[규칙 > 제2조]\n바뀐 문장."
    cache = {text_hash(old_text): CachedEmbedding("[1,0]", {"embedding_model": "m"})}

    hits = match_cached([old_text, changed_text, "새 청크"], cache)

    assert hits[0] is not None and hits[0].vector == "[1,0]"
    assert hits[1] is None and hits[2] is None  # changed or new: must be embedded


def test_model_mismatch_needs_reembedding() -> None:
    assert needs_embedding(False, {}, "gemini-embedding-001")  # no vector yet
    assert needs_embedding(True, {"embedding_model": "old-model"}, "gemini-embedding-001")
    assert needs_embedding(True, {}, "gemini-embedding-001")  # unknown model: redo, never mix
    assert not needs_embedding(True, {"embedding_model": "gemini-embedding-001"}, "gemini-embedding-001")


def test_pgvector_text_format() -> None:
    assert to_pgvector([0.5, -0.25]) == "[0.5,-0.25]"
