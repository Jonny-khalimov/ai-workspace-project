"""Offline: citation parsing, validation and renumbering."""

from uuid import uuid4

import pytest

from core.rag.citations import parse_markers, process_citations
from core.rag.prompt import PromptSource


def sources(count: int) -> list[PromptSource]:
    return [
        PromptSource(n=n, chunk_id=uuid4(), document_id=uuid4(), document_title=f"문서{n}",
                     heading_path=["문서", f"제{n}조"], page_start=n, page_end=None, content=f"내용 {n} " * 80)
        for n in range(1, count + 1)
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("연차는 15일이다[1].", [[1]]),
        ("연차는 15일이다 [1][2].", [[1], [2]]),
        ("연차는 15일이다 [1, 2].", [[1, 2]]),
        ("연차는 15일이다[1,3]", [[1, 3]]),
        ("연차는 15일이다［2］。", [[2]]),  # full-width brackets and Korean/CJK punctuation
        ("목록:\n- 15일[1]\n- 25일 한도[2]", [[1], [2]]),
        ("15일【2】 16일【1, 2】", [[2], [1, 2]]),  # gpt-oss writes lenticular brackets
        ("15일[2†L1-L2]. 60일【3†L2-L3】", [[2], [3]]),  # ... and its native "†lines" style
    ],
)
def test_marker_formats(text: str, expected: list[list[int]]) -> None:
    assert parse_markers(text) == expected


def test_renumbered_in_order_of_first_use() -> None:
    src = sources(4)
    result = process_citations("병가는 60일이다 [3]. 연차는 15일이다 [1][3]. 한도는 25일 [1, 4].", src)
    assert result.text == "병가는 60일이다 [1]. 연차는 15일이다 [2][1]. 한도는 25일 [2][3]."
    assert result.mapping == {3: 1, 1: 2, 4: 3}
    assert [c.n for c in result.citations] == [1, 2, 3]
    assert result.citations[0].chunk_id == src[2].chunk_id  # shown [1] = sent source 3
    assert result.citations[0].heading_path == ["문서", "제3조"]
    assert len(result.citations[0].snippet) <= 201
    assert not result.uncited


def test_lenticular_brackets_are_normalized_in_the_answer() -> None:
    result = process_citations("- 1년: 15일【2】\n- 3년: 16일【2】", sources(2))
    assert result.text == "- 1년: 15일[1]\n- 3년: 16일[1]" and not result.uncited


def test_invalid_markers_are_removed() -> None:
    result = process_citations("연차는 15일이다 [9]. 병가는 60일이다[2][9].", sources(3))
    assert result.text == "연차는 15일이다. 병가는 60일이다[1]."
    assert result.invalid == [9, 9]
    assert [c.n for c in result.citations] == [1]


def test_markers_next_to_korean_punctuation() -> None:
    result = process_citations("연차는 15일입니다[2]. 병가는 60일이에요[1]! 그렇죠[2]?", sources(2))
    assert result.text == "연차는 15일입니다[1]. 병가는 60일이에요[2]! 그렇죠[1]?"


def test_duplicate_numbers_in_one_group_are_merged() -> None:
    assert process_citations("15일 [1, 1][1].", sources(1)).text == "15일 [1][1]."


def test_answer_without_valid_citation_is_uncited() -> None:
    assert process_citations("연차는 15일입니다.", sources(2)).uncited
    assert process_citations("연차는 15일입니다 [7].", sources(2)).uncited


def test_non_citation_brackets_are_left_alone() -> None:
    result = process_citations("[참고] 연차 [1] 표는 [a]", sources(1))
    assert result.text == "[참고] 연차 [1] 표는 [a]"
