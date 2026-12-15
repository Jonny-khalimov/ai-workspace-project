import json

import pytest

from app.config import get_settings
from core.audio.models import Segment
from core.audio.speakers import MAX_SPEAKERS, SpeakerRun, SpeakerRuns, _audio_windows, apply_runs, label_speakers, rename
from core.llm.errors import AllModelsFailedError
from core.llm.gateway import LLMGateway
from core.llm.providers.fake_meeting import FAKE_MEETING
from core.llm.types import AudioInput

pytestmark = pytest.mark.anyio
SEGMENTS = [Segment(start=s, end=e, text=t) for s, e, _, t in FAKE_MEETING]


async def cut(start_s: float, end_s: float) -> AudioInput:
    return AudioInput(data=b"x", mime_type="audio/ogg", duration_s=end_s - start_s)


def test_runs_cover_every_line_even_if_the_model_forgets_some() -> None:
    runs = [SpeakerRun(first=0, last=1, speaker="a"), SpeakerRun(first=4, last=99, speaker="B")]
    assert apply_runs(runs, 0, 6, None) == ["A", "A", "A", "A", "B", "B"]
    assert apply_runs([], 3, 5, "C") == ["C", "C"]  # nothing usable: the speaker before continues


def test_the_speaker_limit_counts_people_not_turns() -> None:
    runs = [SpeakerRun(first=i, last=i, speaker="AB"[i % 2]) for i in range(30)]
    runs += [SpeakerRun(first=30, last=30, speaker="C"), SpeakerRun(first=31, last=31, speaker="  ")]
    labels = apply_runs(runs, 0, 32, None)
    assert labels[28:] == ["A", "B", "C", "C"]  # a late speaker is kept; a blank label is ignored
    many = [SpeakerRun(first=i, last=i, speaker=f"S{i}") for i in range(40)]
    assert len(set(apply_runs(many, 0, 40, None))) == MAX_SPEAKERS


def test_the_answer_schema_has_no_limits() -> None:
    """Gemini refused maxItems=5000 ("too many states for serving") and only the fallback hid it."""
    schema = json.dumps(SpeakerRuns.model_json_schema())
    assert not any(word in schema for word in ("maxItems", "maxLength", "minLength", "minimum", "maximum"))


def test_labels_are_numbered_by_first_appearance() -> None:
    assert rename(["B", "A", "B", "C"]) == ["화자 1", "화자 2", "화자 1", "화자 3"]


def test_long_recordings_are_heard_in_overlapping_windows() -> None:
    segments = [Segment(start=i * 10, end=i * 10 + 9, text="말") for i in range(60)]
    windows = _audio_windows(segments, 300)
    assert [w.first for w in windows][0] == 0 and windows[-1].last == 60
    for before, after in zip(windows, windows[1:], strict=False):
        assert after.first == before.last and after.context < after.first  # known voices are repeated
    assert all(segments[w.last - 1].end - segments[w.context].start <= 300 for w in windows)


async def test_speakers_from_the_recording() -> None:
    gateway = LLMGateway.from_settings(get_settings().model_copy(update={"llm_mode": "fake"}))
    labels, source = await label_speakers(SEGMENTS, cut, gateway)
    assert source == "audio"
    assert labels == ["화자 1", "화자 2", "화자 1", "화자 2", "화자 1", "화자 1", "화자 2", "화자 1"]


async def test_fallback_to_text_and_then_to_one_speaker() -> None:
    gateway = LLMGateway.from_settings(get_settings().model_copy(update={"llm_mode": "fake"}))
    real = gateway.generate_json
    working = {"text": True}

    async def generate_json(messages, *args, **kwargs):  # type: ignore[no-untyped-def]
        if any(m.audio for m in messages) or not working["text"]:
            raise AllModelsFailedError("diarize", ["no quota"])
        return await real(messages, *args, **kwargs)

    gateway.generate_json = generate_json  # type: ignore[method-assign]
    assert (await label_speakers(SEGMENTS, cut, gateway))[1] == "text"
    working["text"] = False
    assert await label_speakers(SEGMENTS, cut, gateway) == (["화자 1"] * 8, "none")
