"""Pure helpers for the admin dashboard (no database): date ranges, rates, changes vs the previous
period, question grouping and PII-safe previews. Offline tests cover all of them."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.retrieval.korean import to_search_terms
from core.security.pii import mask_pii

# Days are counted in Korean time: "today" for a Seoul office starts at 00:00 KST.
DASHBOARD_TZ = ZoneInfo("Asia/Seoul")
DEFAULT_RANGE_DAYS = 30
PREVIEW_CHARS = 200


class RangeError(ValueError):
    """An invalid date range (the API answers 422 with this message)."""


@dataclass(frozen=True)
class DateRange:
    first_day: date  # inclusive, Korean calendar day
    last_day: date  # inclusive

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1

    @property
    def start(self) -> datetime:
        return datetime.combine(self.first_day, time.min, DASHBOARD_TZ)

    @property
    def end(self) -> datetime:
        """Exclusive: midnight after the last day."""
        return datetime.combine(self.last_day + timedelta(days=1), time.min, DASHBOARD_TZ)

    def previous(self) -> "DateRange":
        """The period of the same length right before this one (for "change vs previous")."""
        return DateRange(self.first_day - timedelta(days=self.days), self.first_day - timedelta(days=1))

    def day_list(self) -> list[date]:
        return [self.first_day + timedelta(days=i) for i in range(self.days)]


def today_kst(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(DASHBOARD_TZ).date()


def parse_range(
    first: date | None, last: date | None, *, max_days: int = 90, now: datetime | None = None
) -> DateRange:
    """from/to are inclusive calendar days. Defaults: the last 30 days up to today."""
    today = today_kst(now)
    last = last or today
    first = first or last - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if first > last:
        raise RangeError("'from' must be on or before 'to'.")
    if last > today + timedelta(days=1):
        raise RangeError("'to' is in the future.")
    if (last - first).days + 1 > max_days:
        raise RangeError(f"The date range is limited to {max_days} days.")
    return DateRange(first, last)


def rate(part: float, whole: float) -> float | None:
    """part / whole, or None when there is nothing to divide (shown as "-", not 0%)."""
    return round(part / whole, 4) if whole else None


def change(current: float | None, previous: float | None) -> float | None:
    """Relative change vs the previous period: 0.25 = +25%. None if there is no baseline."""
    if current is None or previous is None or previous == 0:
        return None
    return round((current - previous) / previous, 4)


# --- unanswered questions -------------------------------------------------------------------

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


# Words that say HOW something is asked, not WHAT: "주차 지원금 얼마예요" = "주차 지원금 알려줘".
QUESTION_FILLERS = frozenset({
    "얼마", "방법", "어떻", "어떤", "알리", "나오", "있", "없", "무엇", "뭐", "언제", "어디", "누구", "좀",
    "문의", "궁금", "관련", "내용", "하", "되", "주", "가능", "what", "how", "when", "where", "who", "do", "i",
})
MIN_MERGE_TERMS = 2  # "휴가" alone is too vague to swallow "휴가 신청"


def question_terms(text: str) -> frozenset[str]:
    """Content words of a question: NFC + lowercase, Kiwi's search terms (particles, endings and
    punctuation are gone), minus question fillers and compounds whose parts are also present
    ("자기계발비" next to "자기", "계발", "비")."""
    text = unicodedata.normalize("NFC", text).lower().strip()
    terms = set(to_search_terms(text)) - QUESTION_FILLERS
    compounds = {t for t in terms if _is_compound(t, [p for p in terms if len(p) < len(t)])}
    return frozenset(terms - compounds)


def _is_compound(term: str, parts: list[str]) -> bool:
    """True if `term` is 2+ of the other terms glued together."""

    def split(rest: str, used: int) -> bool:
        if not rest:
            return used >= 2
        return any(rest.startswith(p) and split(rest[len(p):], used + 1) for p in parts)

    return split(term, 0)


def normalize_question(text: str) -> str:
    """Grouping key: the sorted content words, so "휴가 신청은 어떻게 하나요?" and "휴가신청 어떻게
    해요" share one key. Falls back to the punctuation-free text when no content word is left."""
    terms = question_terms(text)
    if terms:
        return " ".join(sorted(terms))  # word order doesn't matter for "same question"
    return " ".join(_PUNCT.sub(" ", unicodedata.normalize("NFC", text).lower()).split())


@dataclass
class QuestionGroup:
    key: str
    question: str  # the most recent wording (PII-masked)
    count: int = 0
    last_asked: datetime | None = None
    examples: list[str] = field(default_factory=list)  # up to 3 other wordings (masked)


def group_questions(rows: Iterable[tuple[str, datetime]], *, limit: int = 20) -> list[QuestionGroup]:
    """Group (question, asked_at) rows by normalized text; most frequent first, then most recent."""
    groups: dict[str, QuestionGroup] = {}
    for question, asked_at in rows:
        if not question or not question.strip():
            continue
        key = normalize_question(question)
        masked = preview(question)
        group = groups.get(key)
        if group is None:
            groups[key] = QuestionGroup(key=key, question=masked, count=1, last_asked=asked_at)
            continue
        group.count += 1
        if group.last_asked is None or asked_at > group.last_asked:
            if group.question not in group.examples and len(group.examples) < 3:
                group.examples.append(group.question)
            group.question, group.last_asked = masked, asked_at
        elif masked != group.question and masked not in group.examples and len(group.examples) < 3:
            group.examples.append(masked)
    ordered = sorted(_merge_subsets(list(groups.values())), key=lambda g: (-g.count, -_ts(g.last_asked)))
    return ordered[:limit]


def _ts(value: datetime | None) -> float:
    return (value or datetime.min.replace(tzinfo=UTC)).timestamp()


def _merge_subsets(groups: list[QuestionGroup]) -> list[QuestionGroup]:
    """Fold a group into a bigger one whose words contain all of its words ("통근버스 시간표" into
    "통근버스 노선 시간표"), if the smaller one has at least MIN_MERGE_TERMS words."""
    kept: list[QuestionGroup] = []
    for group in sorted(groups, key=lambda g: (-len(g.key.split()), -g.count)):
        terms = set(group.key.split())
        supersets = [k for k in kept if terms < set(k.key.split())] if len(terms) >= MIN_MERGE_TERMS else []
        target = max(supersets, key=lambda k: k.count, default=None)
        if target is None:
            kept.append(group)
            continue
        target.count += group.count
        wordings = [group.question, *group.examples]
        if _ts(group.last_asked) > _ts(target.last_asked):  # show the most recent wording
            wordings = [target.question, *group.examples]
            target.question, target.last_asked = group.question, group.last_asked
        for wording in wordings:
            if wording != target.question and wording not in target.examples and len(target.examples) < 3:
                target.examples.append(wording)
    return kept


# --- the public lease page --------------------------------------------------------------------


def summarize_lease(rows: Iterable[dict[str, Any]], r: DateRange) -> dict[str, Any]:
    """lease_usage() rows -> one entry per day (days without visitors too), totals and API calls."""
    series = {d: {"day": d, "analyses": 0, "questions": 0, "refused": 0} for d in r.day_list()}
    totals: dict[str, int] = {"analyses": 0, "analyses_failed": 0, "checks": 0, "questions": 0, "exports": 0,
                              "rate_limited": 0, "turnstile_failed": 0, "injection_flagged": 0}
    names = {"analysis": "analyses", "check": "checks", "question": "questions", "export": "exports"}
    apis: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind, events = row["kind"], int(row["events"])
        if kind == "data_api":
            api = apis.setdefault(row["name"], {"name": row["name"], "calls": 0, "errors": 0, "quota": 0})
            api["calls"] += events
            if row["status"] != "ok":
                api["errors" if row["status"] == "error" else "quota"] += events
            continue
        totals[names.get(kind, kind)] += events
        totals["analyses_failed"] += events if kind == "analysis" and row["status"] != "ok" else 0
        day = series.get(row["day"])
        if day is not None:
            if kind in ("analysis", "question"):
                day[names[kind]] += events
            elif kind in ("rate_limited", "turnstile_failed"):
                day["refused"] += events
    return {"series": list(series.values()), "totals": totals, "data_apis": sorted(apis.values(), key=lambda a: a["name"])}


# --- safe text ------------------------------------------------------------------------------


def preview(text: str | None, max_chars: int = PREVIEW_CHARS) -> str:
    """Masked (phones, 주민등록번호, emails, cards, tokens) and shortened, for any text we return.
    Masked BEFORE cutting, so a cut can never leave half a phone number readable."""
    if not text:
        return ""
    masked = " ".join(mask_pii(text).split())
    return masked if len(masked) <= max_chars else masked[: max_chars - 1].rstrip() + "…"
