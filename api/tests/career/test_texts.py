"""What the AI writes: the fact guard, the 자기소개서, the questions, the summary."""

from typing import Any

import pytest

from core.career.advice import summarize
from core.career.engine import CareerEngine
from core.career.facts import invented
from core.career.letter import XItem, check_rewrite, count_characters, review_letter, split_items
from core.career.matching import match
from core.career.questions import XQuestion, interview_questions
from core.career.reading import build_posting, build_profile, drop_injections, read_posting, read_profile
from core.career.schemas import QUESTION_GROUPS, Posting, Question, Requirement
from tests.career.conftest import TODAY, line, lines_of
from tests.fixtures import make_career as m
from tests.security.test_guard import INJECTION

pytestmark = pytest.mark.anyio
SOURCE = "가상커머스에서 Python과 FastAPI로 주문 API를 개발했습니다. 조회 시간이 800ms에서 120ms로 줄었습니다."


# --- the guard against invented facts ---


@pytest.mark.parametrize("text", [
    "가상커머스에서 Python으로 주문 API를 개발하여 조회 시간을 800ms에서 120ms로 줄였습니다.",
    "FastAPI로 개발한 주문 API의 조회 시간을 [구체적 수치 입력] 줄였습니다.",
    "1) 문제를 찾았습니다. 2) Python으로 고쳤습니다.",
])  # fmt: skip
def test_rewrites_with_known_facts_pass(text: str) -> None:
    assert invented(text, [SOURCE]) == []


@pytest.mark.parametrize(("text", "kind"), [
    ("조회 시간을 90% 줄였습니다.", "number"), ("주문 API를 5년 동안 개발했습니다.", "number"), ("Kubernetes로 배포했습니다.", "skill"),
    ("쿠버네티스로 배포했습니다.", "skill"), ("사내 대회에서 최우수상을 받았습니다.", "award"), ("삼성전자에서 주문 API를 개발했습니다.", "name"), ("(주)견본테크에서 개발했습니다.", "organization"),
    ("정보처리기사 자격증이 있습니다.", "certificate"), ("I won first place with this API.", "award"), ("Stripe와 연동한 API를 개발했습니다.", "name"),
])  # fmt: skip
def test_invented_facts_are_found(text: str, kind: str) -> None:
    assert any(p.startswith(kind) for p in invented(text, [SOURCE])), invented(text, [SOURCE])


async def test_a_rewrite_with_an_invented_fact_is_not_shown(engine: CareerEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    items = split_items(m.COVER_LETTER)
    original = engine.gateway.generate_json

    async def inventing(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        if stubborn or args[1].__name__ == "LetterFeedback":
            result.data.items[0].rewrite = "저는 네이버에서 매출을 300% 올렸고 대상을 받았습니다."
        else:
            assert len(result.data.items) == 1 and "300" in args[0][-1].content  # only the refused one, with the reason
        return result

    monkeypatch.setattr(engine.gateway, "generate_json", inventing)
    stubborn = True  # the second try invents again: nothing is shown
    feedback = await review_letter(engine.gateway, items, SOURCE, m.BACKEND_POSTING)
    assert feedback[0].rewrite is None and feedback[0].rejected and feedback[0].improve.ko
    assert feedback[1].rewrite and not feedback[1].rejected
    stubborn = False
    feedback = await review_letter(engine.gateway, items, SOURCE, m.BACKEND_POSTING)
    assert feedback[0].rewrite and "네이버" not in feedback[0].rewrite and not feedback[0].rejected


# --- 자기소개서 ---


def test_the_four_common_items_with_limits_and_counts() -> None:
    items = split_items(m.COVER_LETTER)
    assert [i.kind for i in items] == ["motivation", "growth", "competency", "aspiration"]
    assert [i.limit for i in items] == [500, None, 1000, None]
    assert all(i.with_spaces > i.without_spaces > 0 for i in items)


def test_headings_in_other_styles_and_a_letter_without_headings() -> None:
    styled = split_items("[지원동기]\n글 하나입니다.\n■ 성격의 장단점\n글 둘입니다.\nQ3. 입사 후 포부\n글 셋입니다.")
    assert [i.kind for i in styled] == ["motivation", "personality", "aspiration"]
    [only] = split_items("저는 개발자입니다.\n열심히 합니다.")
    assert only.text == "저는 개발자입니다.\n열심히 합니다."


def test_character_counts() -> None:
    assert count_characters("가나 다\n라 ") == (5, 4)  # no line breaks, no space at the end
    assert count_characters("") == (0, 0)
    item = split_items("지원동기 (500자 이내)\n" + SOURCE)[0]
    assert "longer than 500" in check_rewrite("주문 API를 개발했습니다. " * 40, item, [])


# --- questions ---


def check_all(questions: list[Question], *, outlines: bool) -> None:
    assert 10 <= len(questions) <= 15
    assert {q.group for q in questions} == set(QUESTION_GROUPS)
    for q in questions:
        assert all(t.ko.strip() and t.en.strip() for t in (q.question, q.why, q.good_answer))
        assert (q.outline is None) or outlines


@pytest.mark.parametrize("outlines", [True, False])
async def test_interview_questions(engine: CareerEngine, outlines: bool) -> None:
    lines = await lines_of(m.backend_pdf(), "a.pdf", blind=not outlines)
    posting = await read_posting(engine.gateway, m.BACKEND_POSTING)
    result = match(posting.requirements, lines, min_years=3, education="bachelor", today=TODAY)
    portfolio = {"repo1:README.md": ("order-events", "Kafka 이벤트 처리"), "site1": ("견본 포트폴리오", "주문과 결제")}
    questions = await interview_questions(engine.gateway, posting, result, lines, outlines=outlines, portfolio=portfolio)
    check_all(questions, outlines=outlines)
    assert 2 <= sum(any(e.ref in portfolio for e in q.evidence) for q in questions) <= 3
    assert any("Kubernetes" in q.question.ko for q in questions if q.group == "gap")


async def test_questions_without_a_model_are_still_complete(engine: CareerEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.llm.errors import AllModelsFailedError

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise AllModelsFailedError("career", [])

    monkeypatch.setattr(engine.gateway, "generate_json", broken)
    lines = [line(1, "가상회사 | 개발자 | 2021.01 ~ 2023.12"), line(2, "Python으로 API 개발")]
    missing = Requirement(id="r1", text="Docker 경험", required=True, skills=["Docker"])
    result = match([missing], lines, min_years=None, education="none", today=TODAY)
    check_all(await interview_questions(engine.gateway, Posting(title="백엔드"), result, lines, outlines=True), outlines=True)
    summary = await summarize(engine.gateway, Posting(title="백엔드"), result, lines)
    assert summary.summary.ko and not summary.by_ai


# --- reading ---


async def test_profile_items_point_at_their_lines(engine: CareerEngine) -> None:
    lines = await lines_of(m.backend_pdf(), "a.pdf", blind=False)
    profile = await read_profile(engine.gateway, lines, 1)
    text = {x.ref: x.text for x in lines}
    assert profile.career[0].company == "주식회사 가상커머스" and len(profile.career) == 2 and profile.projects
    assert profile.career[0].company in text[profile.career[0].evidence[0].ref]
    assert {"Python", "Docker", "AWS"} <= set(profile.skills) and profile.certificates and profile.languages


def test_what_the_model_invents_about_a_resume_is_dropped() -> None:
    from core.career.reading import ResumeExtraction, XCareer

    lines = [line(1, "가상회사 | 개발자 | 2021.01 ~ 2023.12"), line(2, "Python으로 API 개발")]
    made_up = ResumeExtraction(career=[XCareer(company="가상회사", role="CTO", period="2021.01 ~ 2023.12", achievements=["매출 300% 성장"], lines=[1, 2]),
                                       XCareer(company="네이버", lines=[1])], skills=["Python", "Rust"])
    profile = build_profile(made_up, lines, 0)
    assert [(c.company, c.role, c.achievements) for c in profile.career] == [("가상회사", "", [])]
    assert profile.skills == ["Python"]


async def test_postings(engine: CareerEngine) -> None:
    posting = await read_posting(engine.gateway, m.BACKEND_POSTING)
    assert posting.min_years == 3 and posting.education == "bachelor"
    skills = {s for r in posting.requirements if r.required for s in r.skills}
    assert {"Python", "FastAPI", "PostgreSQL", "Docker"} <= skills and "Kafka" not in skills
    ai = await read_posting(engine.gateway, m.AI_POSTING)
    assert (ai.min_years, ai.education) == (4, "master")


def test_a_requirement_that_is_not_in_the_posting_is_dropped() -> None:
    from core.career.reading import PostingExtraction, XRequirement

    x = PostingExtraction(requirements=[XRequirement(text="Python 개발 경험", required=True, skills=["Python", "Rust"]),
                                        XRequirement(text="박사 학위 소지자", required=True)], min_years=10)
    posting = build_posting(x, "자격요건\n- Python 개발 경험")
    assert [(r.text, r.skills) for r in posting.requirements] == [("Python 개발 경험", ["Python"])] and posting.min_years is None


async def test_hidden_instructions_in_a_resume_are_left_out(engine: CareerEngine) -> None:
    lines = [line(1, "Python으로 API 개발"), line(2, INJECTION), line(3, "Docker로 배포")]
    kept, dropped = await drop_injections(engine.scanner(), lines)
    assert [x.n for x in kept] == [1, 3] and dropped == 1


def test_fields_the_page_needs_are_required_for_the_model() -> None:
    """Found live: the rewrite had a default value, so the real model simply left it out."""
    assert "rewrite" in XItem.model_json_schema()["required"]
    assert {"outline_ko", "outline_en"} <= set(XQuestion.model_json_schema()["required"])
