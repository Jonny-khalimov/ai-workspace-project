"""Turn spoken Korean dates ("다음 주 금요일까지") into real dates, counted from the meeting date.

Done in code, not by the language model: models often miscount weekdays, and a wrong deadline looks
just as convincing as a right one. The meeting date is a calendar day in Asia/Seoul, so "내일" after
a meeting at 08:00 in Seoul is right even on a server that still has yesterday (UTC).

Conventions (also listed in the UI help):
  * weeks start on Monday: "다음 주 금요일" = the Friday of the next calendar week
  * a weekday alone = its next occurrence after the meeting day
  * a week or month without a day ("다음 주까지", "이번 달 안에") = its last working day / last day
  * a date without a year = the next time it comes
"""

import calendar
import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo("Asia/Seoul")

_WEEKDAYS = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
_NUMBERS = {"하루": 1, "이틀": 2, "사흘": 3, "나흘": 4, "닷새": 5, "열흘": 10, "보름": 15, "일주일": 7,
            "한 주": 7, "한주": 7, "두 주": 14, "두주": 14}
_WEEKS = ((r"다다음\s*주", 2), (r"다음\s*주|차주|내주", 1), (r"이번\s*주|금주", 0))
_MONTHS = ((r"다다음\s*달", 2), (r"다음\s*달|내달|익월", 1), (r"이번\s*달|이달|금월|당월", 0))


def seoul_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(SEOUL).date()


def resolve_date(text: str, meeting_date: date) -> date | None:
    """The date that `text` names, or None if it names none (or not clearly enough)."""
    t = re.sub(r"\s+", " ", text).strip()

    if m := re.search(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", t):
        return _date(int(m[1]), int(m[2]), int(m[3]))

    if m := re.search(r"(?:(내년|올해|금년)\s*)?(\d{1,2})\s*월\s*(\d{1,2})\s*일", t):
        if m[1]:
            return _date(meeting_date.year + (m[1] == "내년"), int(m[2]), int(m[3]))
        return _next_yearly(int(m[2]), int(m[3]), meeting_date)
    if m := re.search(r"(?:(내년|올해|금년)\s*)?(\d{1,2})\s*월\s*(?:말|말일)", t):
        year = meeting_date.year + (m[1] == "내년" or (not m[1] and int(m[2]) < meeting_date.month))
        return _month_end(year, int(m[2]))
    if m := re.search(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", t):
        return _next_yearly(int(m[1]), int(m[2]), meeting_date)

    for pattern, weeks in _WEEKS:
        if re.search(pattern, t):
            monday = meeting_date - timedelta(days=meeting_date.weekday()) + timedelta(weeks=weeks)
            weekday = re.search(r"([월화수목금토일])요일", t)
            if weekday:
                return monday + timedelta(days=_WEEKDAYS[weekday[1]])
            friday = monday + timedelta(days=4)
            return friday if friday >= meeting_date else monday + timedelta(days=6)
    for pattern, months in _MONTHS:
        if re.search(pattern, t):
            year, month = _add_months(meeting_date.year, meeting_date.month, months)
            if m := re.search(r"(\d{1,2})\s*일", t):
                return _date(year, month, int(m[1]))
            if re.search(r"초|중순", t):
                return None  # "early next month" has no exact day: the words are shown instead
            return _month_end(year, month)

    if m := re.search(r"(\d{1,3})\s*(일|주일|주|개월|달)\s*(?:후|뒤|이내|안에|내로)", t):
        count = int(m[1])
        if m[2] == "일":
            return meeting_date + timedelta(days=count)
        if m[2].startswith("주"):
            return meeting_date + timedelta(weeks=count)
        year, month = _add_months(meeting_date.year, meeting_date.month, count)
        return _date(year, month, min(meeting_date.day, calendar.monthrange(year, month)[1]))
    if m := re.search(rf"({'|'.join(_NUMBERS)})\s*(?:후|뒤|이내|안에|내로)", t):
        return meeting_date + timedelta(days=_NUMBERS[m[1]])

    for word, days in (("글피", 3), ("내일모레", 2), ("모레", 2), ("내일", 1), ("명일", 1), ("오늘", 0), ("금일", 0),
                       ("당일", 0)):
        if word in t:
            return meeting_date + timedelta(days=days)

    if m := re.search(r"([월화수목금토일])요일", t):
        return meeting_date + timedelta(days=(_WEEKDAYS[m[1]] - meeting_date.weekday() - 1) % 7 + 1)
    if re.search(r"월말|말일", t):
        return _month_end(meeting_date.year, meeting_date.month)
    if "연말" in t:
        return date(meeting_date.year, 12, 31)
    if m := re.search(r"(?<!\d)(\d{1,2})\s*일(?!\s*(?:간|동안|정도|째))", t):
        day = int(m[1])
        this_month = _date(meeting_date.year, meeting_date.month, day)
        if this_month and this_month >= meeting_date:
            return this_month
        return _date(*_add_months(meeting_date.year, meeting_date.month, 1), day)
    return None


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:  # "2월 30일": a mistake of the speaker or of the transcription
        return None


def _next_yearly(month: int, day: int, after: date) -> date | None:
    this_year = _date(after.year, month, day)
    return this_year if this_year is None or this_year >= after else _date(after.year + 1, month, day)


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + count
    return index // 12, index % 12 + 1


def _month_end(year: int, month: int) -> date | None:
    return date(year, month, calendar.monthrange(year, month)[1]) if 1 <= month <= 12 else None
