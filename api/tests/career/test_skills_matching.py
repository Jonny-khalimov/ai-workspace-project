"""Skill names and the scoring math: fixed rules, no model anywhere."""

import pytest

from core.career.matching import Weights, date_ranges, education_of, match, years_of_experience
from core.career.reading import required_education
from core.career.schemas import Requirement
from core.career.skills import canonical, find_skills, safe_aliases
from tests.career.conftest import TODAY, line


@pytest.mark.parametrize(("written", "name"), [
    ("리액트", "React"), ("자바스크립트", "JavaScript"), ("스프링", "Spring"), ("쿠버네티스", "Kubernetes"), ("k8s", "Kubernetes"),
    ("파이토치", "PyTorch"), ("포스트그레스", "PostgreSQL"), ("Somethingnew", "Somethingnew"),
])  # fmt: skip
def test_synonyms(written: str, name: str) -> None:
    assert canonical(written) == name


@pytest.mark.parametrize(("text", "found", "absent"), [
    ("리액트로 화면을 개발", {"React"}, set()),
    ("자바스크립트로 개발", {"JavaScript"}, {"Java"}),
    ("I work at Google", set(), {"Go"}),
    ("C++ 개발", {"C++"}, {"C"}),
    ("도커와 쿠버네티스를 운영", {"Docker", "Kubernetes"}, set()),
])  # fmt: skip
def test_find_skills(text: str, found: set[str], absent: set[str]) -> None:
    assert found <= find_skills(text) and not absent & find_skills(text)


def test_aliases_from_the_model_are_checked() -> None:
    assert safe_aliases("Python", ["파이썬", "Java"]) == []  # curated: the model has no say
    accepted = safe_aliases("Triton Inference Server", ["Triton Server", "Python", "a"])
    assert "Python" not in accepted and "a" not in accepted


def req(id_: str, skills: list[str], required: bool = True, **more: object) -> Requirement:
    return Requirement(id=id_, text=" ".join(skills) or "소통", required=required, skills=skills, **more)  # type: ignore[arg-type]


LINES = [line(1, "가상회사 | 개발자 | 2021.01 ~ 2023.12"), line(2, "Python으로 API 개발"), line(3, "Python, Docker, React", "skills"),
         line(4, "Kafka 학습 예정", "skills"), line(5, "컴퓨터공학 학사 졸업", "education")]


def test_the_score_is_the_weighted_sum_that_the_breakdown_shows() -> None:
    result = match([req("r1", ["Python"]), req("r2", ["Docker"]), req("r3", ["Kubernetes"]), req("p1", ["React"], False)],
                   LINES, min_years=4, education="bachelor", today=TODAY)
    status = {r.id: (r.status, r.score) for r in result.requirements}
    assert status == {"r1": ("met", 1.0), "r2": ("weak", 0.6), "r3": ("missing", 0.0), "p1": ("weak", 0.6)}
    parts = {c.id: c for c in result.components}
    assert parts["required"].score == pytest.approx(53.3, abs=0.1)
    assert parts["experience"].score == 75.0 and result.years == 3.0  # 3 of 4 years
    assert parts["education"].score == 100
    assert result.total == pytest.approx(53.33 * 0.55 + 60 * 0.20 + 75 * 0.15 + 100 * 0.10, abs=0.1)
    assert sum(c.weight for c in result.components) == pytest.approx(1) and sum(c.points for c in result.components) == pytest.approx(result.total, abs=0.1)
    assert [e.ref for e in result.requirements[0].evidence][0] == "L2"  # where it was USED comes first


def test_what_the_posting_does_not_ask_for_is_left_out() -> None:
    result = match([req("r1", ["Python"])], LINES, min_years=None, education="none", today=TODAY)
    assert [c.id for c in result.components] == ["required"] and result.total == 100


def test_any_all_weights_and_what_nobody_can_check() -> None:
    either = match([req("r1", ["Java", "Python"], match="any")], LINES, min_years=None, education="none", today=TODAY)
    both = match([req("r1", ["Java", "Python"])], LINES, min_years=None, education="none", today=TODAY)
    assert (either.total, both.total) == (100, 50)
    heavy = match([req("r1", ["Python"], weight=3), req("r2", ["Kubernetes"], weight=1)], LINES, min_years=None, education="none", today=TODAY)
    assert heavy.total == 75
    soft = match([req("r1", ["Python"]), req("r2", [])], LINES, min_years=None, education="none", today=TODAY)
    assert soft.total == 100 and soft.requirements[1].status == "unscored"
    assert match([req("r1", ["Kafka"])], LINES, min_years=None, education="none", today=TODAY).total == 0  # "학습 예정" = not yet


def test_portfolio_share_is_a_share_of_the_total() -> None:
    result = match([req("r1", ["Python"])], LINES, min_years=None, education="none", today=TODAY, portfolio=(3.0, 0.2))
    assert result.components[-1].weight == 0.2 and result.total == pytest.approx(100 * 0.8 + 50 * 0.2)


def test_settings_change_the_weights() -> None:
    lines = [*LINES[:2]]
    strict = match([req("r1", ["Python"]), req("p1", ["Go"], False)], lines, min_years=None, education="none", today=TODAY, weights=Weights(0.5, 0.5))
    assert strict.total == 50


@pytest.mark.parametrize(("text", "months"), [
    ("2021.03 ~ 2024.08", 42), ("2021년 3월 - 2021년 5월", 3), ("Mar 2021 - Present", 70), ("2026.01 ~ 현재", 12), ("2024.08 ~ 2021.03", 0),
])  # fmt: skip
def test_date_ranges(text: str, months: int) -> None:
    assert sum(b - a for a, b in date_ranges(text, TODAY)) == months


def test_overlapping_jobs_count_once() -> None:
    years, evidence = years_of_experience([line(1, "A | 2020.01 ~ 2021.12"), line(2, "B | 2021.01 ~ 2022.12"), line(3, "P | 2010.01 ~ 2019.12", "projects")], TODAY)
    assert years == 3.0 and [e.ref for e in evidence] == ["L1", "L2"]


@pytest.mark.parametrize(("text", "level"), [("컴퓨터공학 학사 졸업", "bachelor"), ("인공지능 석사", "master"), ("B.S. in CS", "bachelor"), ("전문학사", "associate"), ("TOEIC 900", "none")])
def test_education(text: str, level: str) -> None:
    assert education_of(text) == level


def test_a_degree_counts_only_if_it_is_required() -> None:
    assert required_education("자격요건\n- 학사 이상") == "bachelor"
    assert required_education("자격요건\n- 학력 무관") == "none"
    assert required_education("자격요건\n- Python\n우대사항\n- 석사 이상") == "none"
    assert required_education("- 학사 이상 (석사 우대)") in ("none", "bachelor")
