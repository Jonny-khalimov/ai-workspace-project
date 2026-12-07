"""Offline: semantic cache decisions (hit, miss, threshold, team scope, TTL, invalidation)."""

import math
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from core.rag.cache import SemanticCache, cache_scope, should_cache, team_scope
from core.rag.citations import Citation
from tests.rag.fakes import MemoryCacheBackend, unit_vector

pytestmark = pytest.mark.anyio
TEAM_A, TEAM_B = uuid4(), uuid4()
DOC = uuid4()
V1 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


def claims(*teams: UUID) -> dict[str, object]:
    return {"sub": str(uuid4()), "teams": list(teams)}


def citation(doc: UUID = DOC) -> Citation:
    return Citation(n=1, chunk_id=uuid4(), document_id=doc, document_title="취업규칙",
                    heading_path=["취업규칙", "제10조(연차휴가)"], page_start=None, page_end=None, snippet="15일")


class Clock:
    def __init__(self) -> None:
        self.now = V1

    def __call__(self) -> datetime:
        return self.now


async def stored(cache: SemanticCache, backend: MemoryCacheBackend, teams: list[UUID], vector: list[float]) -> UUID:
    backend.docs[DOC] = V1
    entry_id = await cache.store(
        claims(*teams), question="연차는 며칠이에요?", standalone_query="연차휴가는 며칠인가요?",
        embedding=vector, embedding_model="fake-embed", answer="15일입니다 [1].", citations=[citation()],
        team_ids=teams, document_versions={DOC: V1}, model="m",
    )
    assert entry_id is not None
    return entry_id


async def test_hit_for_the_same_query_and_miss_for_another() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    await stored(cache, backend, [TEAM_A], unit_vector(0))
    hit, report = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed")
    assert hit is not None and hit.entry.answer == "15일입니다 [1]." and report.hit
    assert backend.hits == [hit.entry.id]
    miss, _ = await cache.lookup(claims(TEAM_A), unit_vector(3), [TEAM_A], "fake-embed")
    assert miss is None


async def test_threshold() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend, threshold=0.95)
    await stored(cache, backend, [TEAM_A], unit_vector(0))
    just_above = math.acos(0.96)  # cosine 0.96
    just_below = math.acos(0.94)
    hit, _ = await cache.lookup(claims(TEAM_A), unit_vector(0, tilt=just_above), [TEAM_A], "fake-embed")
    assert hit is not None and hit.similarity == pytest.approx(0.96)
    miss, report = await cache.lookup(claims(TEAM_A), unit_vector(0, tilt=just_below), [TEAM_A], "fake-embed")
    assert miss is None and report.similarity == pytest.approx(0.94)


async def test_team_scope_must_be_exactly_the_same_set() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    await stored(cache, backend, [TEAM_A, TEAM_B], unit_vector(0))
    assert team_scope([TEAM_B, TEAM_A]) == team_scope([TEAM_A, TEAM_B])
    same, _ = await cache.lookup(claims(TEAM_A, TEAM_B), unit_vector(0), [TEAM_B, TEAM_A], "fake-embed")
    assert same is not None
    only_a, _ = await cache.lookup(claims(TEAM_A, TEAM_B), unit_vector(0), [TEAM_A], "fake-embed")
    assert only_a is None  # a narrower scope is a different key
    # A member of only team A asking over "A and B" (forged) still gets nothing: RLS hides it.
    forged, _ = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A, TEAM_B], "fake-embed")
    assert forged is None


async def test_other_embedding_model_never_matches() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    await stored(cache, backend, [TEAM_A], unit_vector(0))
    hit, _ = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "another-embed")
    assert hit is None


async def test_expired_entries_are_deleted() -> None:
    backend, clock = MemoryCacheBackend(), Clock()
    cache = SemanticCache(backend, ttl=timedelta(days=7), now=clock)
    await stored(cache, backend, [TEAM_A], unit_vector(0))
    clock.now = V1 + timedelta(days=6, hours=23)
    assert (await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed"))[0] is not None
    clock.now = V1 + timedelta(days=7, seconds=1)
    hit, report = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed")
    assert hit is None and report.removed == ["expired"] and not backend.rows


@pytest.mark.parametrize("change", ["reprocessed", "deleted"])
async def test_invalid_after_a_cited_document_changes(change: str) -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    await stored(cache, backend, [TEAM_A], unit_vector(0))
    if change == "reprocessed":
        backend.docs[DOC] = V1 + timedelta(minutes=5)  # updated_at moved
    else:
        del backend.docs[DOC]
    hit, report = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed")
    assert hit is None and report.removed == ["document_changed"]
    assert not backend.rows  # the stale entry is gone, the next answer is fresh


async def test_store_needs_citations_and_their_versions() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    common = dict(question="q", standalone_query="q", embedding=unit_vector(0), embedding_model="fake-embed",
                  answer="a", team_ids=[TEAM_A], model="m")
    assert await cache.store(claims(TEAM_A), citations=[], document_versions={DOC: V1}, **common) is None  # type: ignore[arg-type]
    assert await cache.store(claims(TEAM_A), citations=[citation()], document_versions={}, **common) is None  # type: ignore[arg-type]
    assert not backend.rows


def test_what_may_be_cached() -> None:
    assert should_cache(status="complete", has_relevant_results=True, uncited=False, cache_hit=False)
    for status in ("not_found", "stopped", "error"):
        assert not should_cache(status=status, has_relevant_results=True, uncited=False, cache_hit=False)
    assert not should_cache(status="complete", has_relevant_results=False, uncited=False, cache_hit=False)
    assert not should_cache(status="complete", has_relevant_results=True, uncited=True, cache_hit=False)
    assert not should_cache(status="complete", has_relevant_results=True, uncited=False, cache_hit=True)


async def test_document_scope_is_part_of_the_key() -> None:
    """ "Ask about this document" and a question over the whole team never share an entry."""
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    backend.docs[DOC] = V1
    other_doc = uuid4()
    assert cache_scope([TEAM_A], [DOC]) == cache_scope([TEAM_A], [DOC, DOC])
    assert cache_scope([TEAM_A], [DOC, other_doc]) == cache_scope([TEAM_A], [other_doc, DOC])
    assert cache_scope([TEAM_A]) != cache_scope([TEAM_A], [DOC])
    await cache.store(
        claims(TEAM_A), question="q", standalone_query="q", embedding=unit_vector(0), embedding_model="fake-embed",
        answer="문서 한 개에서 [1].", citations=[citation()], team_ids=[TEAM_A], document_versions={DOC: V1},
        model="m", document_ids=[DOC],
    )
    unscoped, _ = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed")
    assert unscoped is None
    other, _ = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed", document_ids=[other_doc])
    assert other is None
    scoped, _ = await cache.lookup(claims(TEAM_A), unit_vector(0), [TEAM_A], "fake-embed", document_ids=[DOC])
    assert scoped is not None and scoped.entry.document_ids == [DOC]


async def test_replace_removes_the_old_answer_for_the_same_question() -> None:
    backend = MemoryCacheBackend()
    cache = SemanticCache(backend)
    old = await stored(cache, backend, [TEAM_A], unit_vector(0))
    unrelated = await stored(cache, backend, [TEAM_A], unit_vector(4))
    new = await cache.store(
        claims(TEAM_A), question="q", standalone_query="q", embedding=unit_vector(0), embedding_model="fake-embed",
        answer="새 답변 [1].", citations=[citation()], team_ids=[TEAM_A], document_versions={DOC: V1},
        model="m", replace=True,
    )
    assert set(backend.rows) == {unrelated, new} and old not in backend.rows
