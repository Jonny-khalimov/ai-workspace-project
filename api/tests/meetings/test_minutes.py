"""Minutes: token budgets, map-reduce, validation + repair, and what code checks afterwards."""

import json
from datetime import date
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import get_settings
from apps.meetings.minutes import (
    MAX_OUTPUT_TOKENS,
    DraftAction,
    DraftDecision,
    DraftNextMeeting,
    MeetingFacts,
    Minutes,
    MinutesDraft,
    MinutesWriter,
    due,
    finish,
    merge_drafts,
)
from apps.meetings.owners import Person
from apps.meetings.router import event_start, rename_in_minutes
from core.audio.models import SpokenSegment
from core.llm.catalog import ModelSpec
from core.llm.gateway import LLMGateway
from core.llm.providers.fake_meeting import FAKE_MEETING
from core.tokens import estimate_tokens
from tests.llm.fakes import FakeProvider, make_gateway, ref

MEETING_DAY = date(2026, 12, 10)  # a Thursday
MINSU = Person(uuid4(), "김민수")
FACTS = MeetingFacts(title="마케팅 회의", meeting_date=MEETING_DAY, members=[MINSU])
SEGMENTS = [SpokenSegment(start=s, end=e, text=t, speaker=f"화자 {1 if who == 'A' else 2}") for s, e, who, t in FAKE_MEETING]


def fake_gateway() -> LLMGateway:
    return LLMGateway.from_settings(get_settings().model_copy(update={"llm_mode": "fake"}))


@pytest.mark.anyio
async def test_short_meeting_in_one_call() -> None:
    minutes, actions = finish(await MinutesWriter(fake_gateway()).write(SEGMENTS, FACTS), SEGMENTS, FACTS)
    assert minutes.agenda == ["신제품 출시 일정", "광고 예산"]
    assert [d.refs for d in minutes.decisions] == [[2], [4]]
    assert [(a.owner_name, a.owner_member_id, a.due_date, a.refs) for a in actions] == [
        ("김민수", MINSU.member_id, date(2026, 12, 18), [5]),  # next week's Friday, linked to the member
        ("이서연", None, date(2026, 12, 11), [6]),  # nobody in the organization: the name is kept
    ]
    assert minutes.next_meeting is not None
    assert (minutes.next_meeting.date, minutes.next_meeting.time) == (date(2026, 12, 14), "15:00")


@pytest.mark.anyio
async def test_long_meeting_stays_within_the_token_budget_and_loses_nothing() -> None:
    gateway = fake_gateway()
    sizes: list[int] = []
    real = gateway.generate_json

    async def generate_json(messages, schema, **kwargs):  # type: ignore[no-untyped-def]
        sizes.append(sum(estimate_tokens(m.content) for m in messages))
        return await real(messages, schema, **kwargs)

    gateway.generate_json = generate_json  # type: ignore[method-assign]
    filler = [SpokenSegment(start=100 + i, end=101 + i, text=f"이것은 {i}번째 일반적인 발언이며 특별한 내용은 없습니다.", speaker="화자 1")
              for i in range(400)]
    segments = [*SEGMENTS[:6], *filler, *SEGMENTS[6:]]
    writer = MinutesWriter(gateway, budget_tokens=6000)
    draft = await writer.write(segments, FACTS)
    assert len(sizes) > 3
    assert all(size + writer._schema_tokens + MAX_OUTPUT_TOKENS <= 6000 for size in sizes)
    minutes, actions = finish(draft, segments, FACTS)
    assert [a.owner_name for a in actions] == ["김민수", "이서연"]  # from the first and from the last part
    assert actions[1].refs == [406]  # line numbers count through all parts
    assert minutes.next_meeting is not None


@pytest.mark.anyio
async def test_invalid_json_is_repaired_once() -> None:
    good = json.dumps({"overview": "요약", "decisions": [{"text": "결정", "refs": [0]}]})
    provider = FakeProvider("fake", {"m": ['{"overview": 5, "decisions": "none"}', good]})
    spec = ModelSpec(max_context_tokens=32_000, supports_json=True, supports_vision=False)
    gateway = make_gateway({"fake": provider}, [ref("fake", "m", spec)])[0]
    draft = await MinutesWriter(gateway, budget_tokens=8000)._call("system", "lines")
    assert draft.overview == "요약" and len(provider.calls) == 2


def test_merging_by_code_removes_repetitions() -> None:
    a = MinutesDraft(overview="앞.", decisions=[DraftDecision(text="출시일은 1월 15일로 결정", refs=[1])],
                     action_items=[DraftAction(owner="민수", task="예산안 작성", refs=[2])])
    b = MinutesDraft(overview="뒤.", decisions=[DraftDecision(text="출시일은 1월 15일로 결정함", refs=[9])],
                     action_items=[DraftAction(owner="서연", task="예산안 작성", refs=[8])],
                     next_meeting=DraftNextMeeting(text="다음 주"))
    merged = merge_drafts([a, b])
    assert merged.overview == "앞. 뒤." and len(merged.decisions) == 1
    assert [x.owner for x in merged.action_items] == ["민수", "서연"]  # the same task of two people is two tasks
    assert merged.next_meeting is not None


def test_code_checks_references_and_dates() -> None:
    draft = MinutesDraft(
        overview="요약", decisions=[DraftDecision(text="결정", refs=[99, 3, 3, -1])],
        action_items=[DraftAction(owner="화자 2", task="자료 정리", due_text="다음 달 초", due_date="2020-01-01"), DraftAction(task="  ")],
    )
    minutes, actions = finish(draft, SEGMENTS, FACTS)
    assert minutes.decisions[0].refs == [3]  # lines that do not exist are dropped
    assert minutes.attendees == ["화자 1", "화자 2"]  # nobody was entered: the speakers
    assert len(actions) == 1 and actions[0].owner_member_id is None
    assert actions[0].due_date is None and "다음 달 초" in actions[0].task  # the words are kept


def test_an_owner_known_only_by_voice_must_be_checked() -> None:
    draft = MinutesDraft(overview="요약", action_items=[
        DraftAction(owner=name, task="자료 정리") for name in ("화자 2", "화자3", "Speaker 1", "김민수", "이서연", None)])
    _, actions = finish(draft, SEGMENTS, FACTS)
    assert [a.owner_confirmed for a in actions] == [False, False, False, True, True, True]


def test_our_date_wins_over_the_models_date() -> None:
    assert due("다음 주 금요일까지", "2026-12-25", MEETING_DAY) == date(2026, 12, 18)
    assert due("", "2026-12-25", MEETING_DAY) is None  # no deadline was spoken
    assert due("창립기념일까지", "2027-03-02", MEETING_DAY) == date(2027, 3, 2)
    assert due("창립기념일까지", "2031-03-02", MEETING_DAY) is None


def test_edited_minutes_are_validated() -> None:
    with pytest.raises(ValidationError):
        Minutes.model_validate({"overview": "x", "unknown": 1})
    with pytest.raises(ValidationError):
        Minutes.model_validate({"next_meeting": {"text": "x", "time": "25:00"}})


def test_renaming_a_speaker_in_the_text() -> None:
    minutes = Minutes(overview="화자 1이 화자 12에게 설명", attendees=["화자 1", "김민수"])
    renamed = rename_in_minutes(minutes, "화자 1", "김민수")
    # The Korean particle follows the new name: 일+이, but 김민수+가.
    assert renamed.overview == "김민수가 화자 12에게 설명" and renamed.attendees == ["김민수"]


def test_calendar_start_is_marked_when_it_is_a_guess() -> None:
    start, guessed = event_start(date(2026, 12, 14), "15:00", MEETING_DAY)
    assert start.isoformat() == "2026-12-14T15:00:00+09:00" and not guessed
    assert event_start(date(2026, 12, 14), None, MEETING_DAY)[1] and event_start(None, None, MEETING_DAY)[1]
