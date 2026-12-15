"""Relative dates are resolved by code against the meeting date (Asia/Seoul); names only when clear."""

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from apps.meetings.dates import resolve_date, seoul_today
from apps.meetings.owners import Person, clean_name, match_owner

THURSDAY = date(2026, 12, 10)


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("다음 주 금요일까지", date(2026, 12, 18)),
        ("다음주 월요일", date(2026, 12, 14)),
        ("이번 주 금요일", date(2026, 12, 11)),
        ("다다음 주 화요일", date(2026, 12, 22)),
        ("차주 수요일", date(2026, 12, 16)),
        ("금요일까지", date(2026, 12, 11)),
        ("목요일까지", date(2026, 12, 17)),  # the meeting was on a Thursday: the next one
        ("다음 주까지", date(2026, 12, 18)),
        ("이번 주 안에", date(2026, 12, 11)),
        ("오늘 중으로", date(2026, 12, 10)),
        ("내일까지", date(2026, 12, 11)),
        ("내일모레", date(2026, 12, 12)),
        ("모레 오전", date(2026, 12, 12)),
        ("3일 뒤", date(2026, 12, 13)),
        ("2주 후", date(2026, 12, 24)),
        ("일주일 안에", date(2026, 12, 17)),
        ("한 달 정도", None),
        ("1개월 후", date(2027, 1, 10)),
        ("이번 달 말까지", date(2026, 12, 31)),
        ("월말", date(2026, 12, 31)),
        ("다음 달 5일", date(2027, 1, 5)),
        ("다음 달 초", None),
        ("내년 1월 15일", date(2027, 1, 15)),
        ("12월 20일", date(2026, 12, 20)),
        ("1월 5일", date(2027, 1, 5)),  # already past this year
        ("2월 말", date(2027, 2, 28)),
        ("12/24까지", date(2026, 12, 24)),
        ("20일까지", date(2026, 12, 20)),
        ("5일까지", date(2027, 1, 5)),
        ("2027년 3월 2일", date(2027, 3, 2)),
        ("2027-03-02", date(2027, 3, 2)),
        ("2월 30일", None),
        ("최대한 빨리", None),
        ("", None),
    ],
)
def test_resolve_date(spoken: str, expected: date | None) -> None:
    assert resolve_date(spoken, THURSDAY) == expected


def test_today_is_the_day_in_seoul_not_in_utc() -> None:
    # 16:30 UTC on the 10th is already 01:30 on the 11th in Seoul.
    assert seoul_today(datetime(2026, 12, 10, 16, 30, tzinfo=UTC)) == date(2026, 12, 11)
    assert resolve_date("내일", seoul_today(datetime(2026, 12, 31, 15, 0, tzinfo=UTC))) == date(2027, 1, 2)


MINSU, SEOYEON, OTHER_MINSU = (Person(uuid4(), n) for n in ("김민수", "이서연", "박민수"))


@pytest.mark.parametrize("spoken", ["김민수", "김민수 님", "김민수 대리님", "김민수씨", "민수 씨", "김 민수"])
def test_one_clear_match(spoken: str) -> None:
    assert match_owner(spoken, [], [MINSU, SEOYEON]) == MINSU


def test_unclear_names_are_not_matched() -> None:
    assert match_owner("민수", [], [MINSU, OTHER_MINSU]) is None  # two people fit
    assert match_owner("민수", [MINSU], [MINSU, OTHER_MINSU]) == MINSU  # but only one was in the meeting
    assert match_owner("김 대리", [], [MINSU]) is None
    assert match_owner("화자 1", [], [MINSU]) is None
    assert match_owner("정하늘", [MINSU], [MINSU, SEOYEON]) is None
    twins = [Person(uuid4(), "김민수"), Person(uuid4(), "김민수")]
    assert match_owner("김민수", twins, twins) is None


def test_clean_name_keeps_a_bare_title() -> None:
    assert (clean_name("이서연 팀장님"), clean_name("팀장님")) == ("이서연", "팀장님")
