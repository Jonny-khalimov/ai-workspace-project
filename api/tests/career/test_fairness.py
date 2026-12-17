"""Runs the fairness pairs and the quality labels of evals/career_bias in every offline test run (CI)."""

import pytest

from core.career.engine import CareerEngine
from evals.career_bias.pairs import run_pairs
from evals.career_bias.quality import run_quality
from tests.fixtures import make_career as m

pytestmark = pytest.mark.anyio


async def test_pairs_get_exactly_the_same_result(engine: CareerEngine) -> None:
    results = await run_pairs(engine)
    assert {r.attribute for r in results} == {*m.BIAS_PAIRS, "portfolio_owner"}
    assert [r for r in results if not r.passed] == []


async def test_expected_skills_are_found(engine: CareerEngine) -> None:
    results = await run_quality(engine)
    assert len(results) == 5 and [(r.name, r.wrong) for r in results if r.wrong] == []
