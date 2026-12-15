"""Cutting a recording into overlapping pieces, and joining the transcripts without double words."""

import pytest

from core.audio.chunks import clean_segments, join_chunks, plan_chunks
from core.audio.detect import detect_audio
from core.audio.models import Segment, clock
from core.llm.types import SttSegment


def seg(start: float, end: float, text: str) -> Segment:
    return Segment(start=start, end=end, text=text)


def test_plan_chunks_overlap_and_cover_everything() -> None:
    chunks = plan_chunks(1500, 600, 2)
    assert [(c.start_s, c.end_s) for c in chunks] == [(0, 600), (598, 1198), (1196, 1500)]
    assert [c.idx for c in chunks] == [0, 1, 2]


def test_a_short_recording_is_one_piece_and_a_tiny_rest_is_not_a_piece() -> None:
    assert [(c.start_s, c.end_s) for c in plan_chunks(19.5)] == [(0, 19.5)]
    assert [(c.start_s, c.end_s) for c in plan_chunks(603)] == [(0, 603)]


def test_three_pieces_fit_into_groqs_hourly_audio_limit() -> None:
    assert sum(c.end_s - c.start_s for c in plan_chunks(10_000)[:3]) <= 1800


def test_words_in_the_overlap_are_kept_once() -> None:
    first = [seg(590, 596, "광고 예산을 봅시다."), seg(596, 600, "예산은 다음 주에 확정합니다.")]
    second = [seg(598, 600.4, "다음 주에 확정합니다."), seg(600.5, 605, "다음 안건입니다.")]
    joined = join_chunks([first, second], [0, 598])
    assert [s.text for s in joined] == ["광고 예산을 봅시다.", "예산은 다음 주에 확정합니다.", "다음 안건입니다."]


def test_a_sentence_across_the_cut_is_joined_even_with_different_spacing_and_broken_words() -> None:
    # Piece 1 ends in the middle of "확정합니다", piece 2 starts in the middle of "다음".
    first = [seg(594, 600, "예산은 다음주에 확저")]
    second = [seg(598, 606, "음 주에 확정합니다. 이의 있으신가요?")]
    joined = join_chunks([first, second], [0, 598])
    assert "".join(s.text for s in joined).replace(" ", "") == "예산은다음주에확정합니다.이의있으신가요?"
    assert joined[1].start >= joined[0].end - 0.01


def test_different_words_around_the_cut_are_never_removed() -> None:
    first = [seg(595, 600, "이 부분은 찬성합니다.")]
    second = [seg(599, 604, "저는 반대 의견입니다.")]
    assert len(join_chunks([first, second], [0, 598])) == 2


def test_silence_at_the_cut_changes_nothing() -> None:
    first, second = [seg(580, 590, "네, 좋습니다.")], [seg(601, 605, "네, 좋습니다.")]
    assert len(join_chunks([first, second], [0, 598])) == 2  # said twice, really
    assert join_chunks([[], second], [0, 598]) == second
    assert join_chunks([first, []], [0, 598]) == first


def test_clean_segments_shifts_times_and_drops_inventions_over_silence() -> None:
    segments = [
        SttSegment(start=1, end=2, text=" 시작합니다 "),
        SttSegment(start=3, end=4, text="시청해 주셔서 감사합니다", no_speech_prob=0.9, avg_logprob=-1.4),
        SttSegment(start=4, end=5, text="조용히 말한 문장", no_speech_prob=0.9, avg_logprob=-0.2),
        SttSegment(start=5, end=6, text="  "),
    ]
    assert [(s.start, s.text) for s in clean_segments(segments, 598)] == [(599, "시작합니다"), (602, "조용히 말한 문장")]


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
        (b"OggS\x00\x02", "ogg"),
        (b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\x82\x84webm", "webm"),
        (b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\x82\x88matroska", None),
        (b"\x00\x00\x00\x20ftypM4A ", "m4a"),
        (b"ID3\x04\x00", "mp3"),
        (b"\xff\xfb\x90\x00", "mp3"),
        (b"\xff\xf1\x50\x80", None),  # AAC in ADTS
        (b"%PDF-1.7", None),
        (b"FORM\x00\x0d\x31\x44AIFC", None),
        (b"#EXTM3U\nhttp://", None),
        (b"", None),
    ],
)
def test_detect_audio_by_content(head: bytes, expected: str | None) -> None:
    assert detect_audio(head) == expected


def test_clock() -> None:
    assert (clock(754.9), clock(3754), clock(-1)) == ("12:34", "1:02:34", "00:00")
