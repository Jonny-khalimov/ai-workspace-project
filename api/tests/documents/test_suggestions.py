"""Offline: suggested questions from heading titles (no LLM call)."""

from apps.documents.suggestions import clean_heading, spread, suggest_questions


def test_articles_come_first_and_are_spread_over_the_document() -> None:
    headings = [f"제{i}조(조항{i})" for i in range(1, 21)] + ["출장비 정산"]
    questions = suggest_questions(headings)
    assert questions == [
        "제1조(조항1)에 대해 알려줘",
        "제6조(조항6)에 대해 알려줘",
        "제11조(조항11)에 대해 알려줘",
        "제16조(조항16)에 대해 알려줘",
    ]


def test_cleanup_dedupe_and_fill_with_other_headings() -> None:
    headings = ["취업규칙", "제3장 휴가 및 경비", "제10조(연차휴가)", "제10조(연차휴가)", "1. 출장비 정산", "가", "x" * 40]
    assert suggest_questions(headings, titles=["취업규칙"]) == [
        "제10조(연차휴가)에 대해 알려줘",
        "출장비 정산에 대해 알려줘",
    ]


def test_clean_heading() -> None:
    assert clean_heading("  제 10 조 (연차)  ") == "제 10 조 (연차)"
    assert clean_heading("(2) 신청 방법") == "신청 방법"
    assert clean_heading("① 지급 기준") == "지급 기준"
    assert clean_heading("제2장 근무") is None  # a chapter is too broad
    assert clean_heading("") is None


def test_spread() -> None:
    assert spread([1, 2], 4) == [1, 2]
    assert spread(list(range(8)), 4) == [0, 2, 4, 6]
