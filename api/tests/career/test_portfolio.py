"""Portfolio review: signals from code, the evidence guard, coverage, the PDF."""

from typing import Any

import pytest

from core.career.engine import CareerEngine
from core.career.portfolio.fake_web import SITE
from core.career.portfolio.review import PortfolioRubric, XPoint, XProjectScores, XScore, _merge, review_portfolio
from core.career.portfolio.schemas import CRITERIA, Material
from core.career.portfolio.signals import rule_scores
from core.career.portfolio.sources import Collected, github_target, pdf_material, render_pdf
from tests.fixtures import make_career as m

pytestmark = pytest.mark.anyio
PROFILE = "https://github.com/sample-gildong"


async def read(engine: CareerEngine, *links: str, blind: bool = False) -> Collected:
    return await engine.portfolio_reader(engine.scanner()).read(links, frozenset({"Python", "Kafka"}), name="홍길동", blind=blind)


def by_title(found: Collected, title: str) -> Material:
    return next(x for x in found.materials if x.title == title)


async def test_signals_of_a_strong_and_a_weak_repository(engine: CareerEngine) -> None:
    found = await read(engine, PROFILE)
    assert [x.title for x in found.materials] == ["order-events", "todo-app"]  # the relevant one first, the fork not at all
    strong, weak = (by_title(found, t) for t in ("order-events", "todo-app"))
    for id_ in ("readme", "setup", "screenshots", "tech_stack", "tests", "ci", "demo", "license", "activity"):
        assert strong.signal(id_) == "good", id_  # type: ignore[arg-type]
    for id_ in ("readme", "tests", "ci", "demo", "license"):
        assert weak.signal(id_) == "missing", id_  # type: ignore[arg-type]
    assert strong.signal("links") in ("partial", "missing")  # the dead article
    assert ".github/workflows/ci.yml" in {e.quote for s in strong.signals for e in s.evidence}
    a, b = rule_scores(strong, frozenset({"Python", "Kafka"})), rule_scores(weak, frozenset({"Python", "Kafka"}))
    assert all(a[c] >= b[c] for c in CRITERIA) and sum(a.values()) >= sum(b.values()) + 8


async def test_no_personal_data_and_no_scripts_in_what_the_model_reads(engine: CareerEngine) -> None:
    found = await read(engine, PROFILE, SITE)
    text = "\n".join(t for x in found.materials for t in x.texts.values())
    assert "주문" in text and "[OWNER]" in text
    for secret in ("홍길동", "gildong", "010-1234-5678", "SCRIPT_TEXT_MUST_NOT_APPEAR", "color: red"):
        assert secret not in text


async def test_coverage_says_what_could_not_be_read_and_why(engine: CareerEngine) -> None:
    found = await read(engine, "https://github.com/sample-gildong/secret-repo", "http://internal.sample-dev.test/", "https://dead.sample-dev.test/", SITE)
    assert not [x for x in found.materials if x.kind == "repo"]
    skipped = [c for c in found.coverage if c.status == "skipped"]
    assert len(skipped) >= 3 and all(c.reason.ko and c.reason.en for c in skipped)
    blind = await read(engine, PROFILE, SITE, blind=True)
    assert all(x.url is None for x in blind.materials) and not any("sample" in c.label for c in blind.coverage)


async def test_review(engine: CareerEngine) -> None:
    found = await read(engine, PROFILE, SITE)
    review = await review_portfolio(engine.gateway, found.materials, found.coverage, None)
    for p in review.projects:
        assert [s.criterion for s in p.scores] == list(CRITERIA) and all(1 <= s.score <= 5 for s in p.scores)
    assert 1 <= len(review.strengths) <= 3 and 1 <= len(review.improvements) <= 3 and 3 <= len(review.recommendations) <= 5
    assert "todo-app" in " ".join(r.text.en for r in review.recommendations)
    assert "not executed" in review.limit_note.en and review.by_ai


async def test_the_evidence_guard(engine: CareerEngine) -> None:
    """A score without a source we really read, or with an invented fact, is replaced by the rule score."""
    found = await read(engine, PROFILE)
    ids = {x.title: x.id for x in found.materials}
    strong = ids["order-events"]
    good = f"{strong}:README.md"

    def score(criterion: str, comment: str, refs: list[str], value: int = 5) -> XScore:
        return XScore(criterion=criterion, score=value, comment_ko=comment, comment_en="See the source.", refs=refs)

    rubric = PortfolioRubric(
        projects=[XProjectScores(id=strong, scores=[
            score("impact", "주문 응답 시간을 900ms에서 150ms로 줄였습니다.", [good]),
            score("depth", "설계가 좋습니다.", [f"{strong}:src/engine.rs"]),  # a file that does not exist
            score("documentation", "사용자 5만 명이 사용합니다.", [good]),  # an invented number
            score("ownership", "Rust로 직접 구현했습니다.", [good]),  # an invented technology
        ]), XProjectScores(id=ids["todo-app"], scores=[score("completeness", "완성도가 높습니다.", [f"{ids['todo-app']}:app.js"])])],
        summary_ko="요약입니다.", summary_en="A summary.",
        strengths=[XPoint(ko="하루 900만 명이 사용합니다.", en="9 million daily users.", refs=[good])],
    )
    review = _merge(found.materials, [rubric], found.coverage, frozenset(), "")
    scores = {(p.title, s.criterion): s for p in review.projects for s in p.scores}
    assert scores["order-events", "impact"].by_ai
    assert not any(scores["order-events", c].by_ai for c in ("depth", "documentation", "ownership"))
    weak = scores["todo-app", "completeness"]
    assert weak.score <= 2  # no tests, no CI, no demo: a nice comment cannot lift it
    assert not any("900만" in p.text.ko for p in review.strengths)


async def test_the_rating_for_hr_ignores_the_model(engine: CareerEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    found = await read(engine, PROFILE)
    first = await review_portfolio(engine.gateway, found.materials, [], None)
    original = engine.gateway.generate_json

    async def generous(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        for p in result.data.projects:
            for s in p.scores:
                s.score = 5
        return result

    monkeypatch.setattr(engine.gateway, "generate_json", generous)
    second = await review_portfolio(engine.gateway, found.materials, [], None)
    assert first.rating == second.rating


async def test_design_pdf_pages_are_limited_and_contact_data_is_covered() -> None:
    total, images, texts = render_pdf(m.design_pdf(), 2, None)
    assert total == 3 and len(images) == 2 and all(i[:2] == b"\xff\xd8" for i in images)
    material, coverage = pdf_material(total, images, texts, None)
    assert coverage.status == "partial" and "010-3333-4444" not in "\n".join(material.texts.values())
    assert list(material.texts)[0].endswith("p1")


def test_github_addresses() -> None:
    assert github_target("github.com/a/b.git") == ("a", "b") and github_target("https://github.com/a") == ("a", None)
    assert github_target("https://github.com.evil.test/a/b") is None and github_target("https://example.com/github.com/a") is None
