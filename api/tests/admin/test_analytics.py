"""Step 13 offline: date ranges, rates, changes vs the previous period, percentiles, unanswered-question
grouping and PII masking of dashboard text."""

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from app.admin_metrics.analytics import (
    DateRange,
    RangeError,
    change,
    group_questions,
    normalize_question,
    parse_range,
    preview,
    rate,
    summarize_lease,
)

NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # 12:00 in Seoul


def percentile_cont(values: list[float], q: float) -> float:
    """PostgreSQL's percentile_cont (linear interpolation). The integration test checks the SQL
    numbers against this."""
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low, high = math.floor(pos), math.ceil(pos)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


# --- date ranges -------------------------------------------------------------------------------


def test_default_range_is_the_last_30_korean_days() -> None:
    r = parse_range(None, None, now=NOW)
    assert (r.first_day, r.last_day, r.days) == (date(2026, 11, 10), date(2026, 12, 9), 30)
    assert r.start.isoformat() == "2026-11-10T00:00:00+09:00"
    assert r.end.isoformat() == "2026-12-10T00:00:00+09:00"  # exclusive


def test_range_validation() -> None:
    assert parse_range(date(2026, 9, 11), date(2026, 12, 9), now=NOW).days == 90
    with pytest.raises(RangeError, match="90 days"):
        parse_range(date(2026, 9, 10), date(2026, 12, 9), now=NOW)
    with pytest.raises(RangeError, match="before"):
        parse_range(date(2026, 12, 9), date(2026, 12, 1), now=NOW)
    with pytest.raises(RangeError, match="future"):
        parse_range(None, NOW.date() + timedelta(days=5), now=NOW)


def test_previous_period_has_the_same_length_and_ends_the_day_before() -> None:
    r = DateRange(date(2026, 12, 3), date(2026, 12, 9))
    prev = r.previous()
    assert (prev.first_day, prev.last_day) == (date(2026, 11, 26), date(2026, 12, 2))
    assert prev.end == r.start


# --- rates, changes, percentiles -----------------------------------------------------------------


def test_rate_and_change() -> None:
    assert rate(18, 120) == 0.15  # e.g. cache hit rate
    assert rate(3, 0) is None  # no questions: "-", not 0%
    assert change(150, 100) == 0.5
    assert change(80, 100) == -0.2
    assert change(10, 0) is None and change(None, 5) is None


def test_percentile_matches_postgres_percentile_cont() -> None:
    latencies = [100.0, 200.0, 300.0, 400.0, 1000.0]
    assert percentile_cont(latencies, 0.5) == 300.0
    assert percentile_cont(latencies, 0.95) == pytest.approx(880.0)  # 400 + 0.8 * 600


# --- unanswered-question grouping -----------------------------------------------------------------


def test_same_question_in_different_wordings_gets_one_key() -> None:
    assert normalize_question("주차 지원금은 얼마인가요?") == normalize_question("주차지원금 얼마나 나와요?")
    assert normalize_question("자기계발비 신청 방법") == normalize_question("자기계발비는 어떻게 신청해요?")
    assert normalize_question("VPN 접속?") == normalize_question("vpn 접속!")  # case + punctuation
    assert normalize_question("휴가") != normalize_question("출장비")


def test_group_questions_counts_merges_subsets_and_keeps_the_latest_wording() -> None:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    rows = [
        ("통근버스 노선 시간표", t0),
        ("통근버스 시간표 알려주세요", t0 + timedelta(days=2)),  # its words are inside the first: merged
        ("주차 지원금은 얼마인가요?", t0),
        ("주차 지원금 얼마예요", t0 + timedelta(days=1)),
        ("주차지원금 얼마나 나와요?", t0 + timedelta(hours=1)),
        ("휴가", t0),
        ("휴가 신청", t0),  # "휴가" alone is too vague to be merged into this
        ("   ", t0),
    ]
    groups = group_questions(rows)
    by_count = [(g.question, g.count) for g in groups]
    assert by_count[0] == ("주차 지원금 얼마예요", 3)  # most frequent first; latest wording shown
    assert ("통근버스 시간표 알려주세요", 2) in by_count
    assert {"휴가", "휴가 신청"} <= {g.question for g in groups}
    parking = groups[0]
    assert parking.last_asked == t0 + timedelta(days=1)
    assert set(parking.examples) == {"주차 지원금은 얼마인가요?", "주차지원금 얼마나 나와요?"}


# --- PII masking ---------------------------------------------------------------------------------


def test_preview_masks_pii_before_shortening() -> None:
    text = "제 번호 010-1234-5678, 주민번호 900101-1234567, 메일 hong@example.com 로 연락 주세요"
    masked = preview(text)
    assert "010-1234-5678" not in masked and "1234567" not in masked and "hong@" not in masked
    assert "[PHONE]" in masked and "900101-*******" in masked and "h***@example.com" in masked
    cut = preview("가" * 50 + " 010-9876-5432", max_chars=55)
    assert "9876" not in cut  # masked first, so a cut can't leave digits readable
    assert preview(None) == ""


def test_grouped_questions_are_masked() -> None:
    groups = group_questions([("010-1234-5678 담당자가 누구야?", NOW)])
    assert groups[0].question == "[PHONE] 담당자가 누구야?"


def test_lease_usage_is_summed_per_day() -> None:
    first, last = date(2026, 12, 14), date(2026, 12, 16)

    def row(day: date, kind: str, events: int, name: str = "", status: str = "ok") -> dict:
        return {"day": day, "kind": kind, "name": name, "status": status, "events": events}

    result = summarize_lease([
        row(first, "analysis", 3), row(first, "analysis", 1, status="error"), row(last, "question", 2),
        row(last, "rate_limited", 4, "lease_ip_day"), row(last, "turnstile_failed", 1),
        row(last, "data_api", 12, "molit_villa"), row(last, "data_api", 2, "molit_villa", "quota"),
    ], DateRange(first, last))  # fmt: skip
    assert [d["analyses"] for d in result["series"]] == [4, 0, 0] and result["series"][2]["refused"] == 5
    assert result["totals"]["analyses"] == 4 and result["totals"]["analyses_failed"] == 1
    assert result["data_apis"] == [{"name": "molit_villa", "calls": 14, "errors": 0, "quota": 2}]
