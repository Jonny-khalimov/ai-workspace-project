"""Cut a long recording into pieces for speech-to-text, and join the transcripts again.

Why pieces: the speech-to-text API takes at most 25 MB per file, and one failed or rate-limited
piece must not throw away an hour of work. Why overlap: a cut at exactly 10:00 can go through the
middle of a word. Each piece starts 2 s before the previous one ends, so every word is complete in
at least one of them. The price: the words of those 2 s come back twice and must be removed once.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from core.audio.models import Segment
from core.llm.types import SttSegment

MIN_LAST_CHUNK_S = 5.0  # a shorter rest is added to the piece before it
CHARS_PER_SECOND = 12  # fast Korean speech is ~8-10 syllables per second
MIN_MATCH_CHARS = 3  # shorter matches ("네", "은") are chance
MAX_EDGE_CHARS = 5  # a word broken by the cut may leave this much garbage next to the match

_VISIBLE = re.compile(r"\w")


@dataclass(frozen=True)
class AudioChunk:
    idx: int
    start_s: float
    end_s: float


def plan_chunks(duration_s: float, chunk_s: float = 600.0, overlap_s: float = 2.0) -> list[AudioChunk]:
    """`chunk_s` includes the overlap. 1500 s -> 0-600, 598-1198, 1196-1500."""
    if chunk_s <= overlap_s:
        raise ValueError("chunk_s must be longer than overlap_s")
    chunks: list[AudioChunk] = []
    start = 0.0
    while True:
        end = start + chunk_s
        if end + MIN_LAST_CHUNK_S >= duration_s:
            end = duration_s
        chunks.append(AudioChunk(len(chunks), start, end))
        if end >= duration_s:
            return chunks
        start = end - overlap_s


def clean_segments(segments: Sequence[SttSegment], offset_s: float) -> list[Segment]:
    """Times within the whole recording; empty phrases and inventions over silence are dropped.
    (Whisper writes things like "시청해 주셔서 감사합니다" into silence, with a high no_speech_prob
    and a low avg_logprob. 0.6 and -1.0 are the limits of the original Whisper code.)"""
    return [
        Segment(start=round(s.start + offset_s, 2), end=round(s.end + offset_s, 2), text=s.text.strip())
        for s in segments
        if s.text.strip() and not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)
    ]


def join_chunks(chunks: Sequence[Sequence[Segment]], starts: Sequence[float]) -> list[Segment]:
    """One transcript from the pieces' segments. `starts[i]` = where piece i starts."""
    joined: list[Segment] = []
    for segments, start in zip(chunks, starts, strict=True):
        joined = _join(joined, list(segments), start) if joined else list(segments)
    return [s for s in joined if _VISIBLE.search(s.text)]


def _join(before: list[Segment], after: list[Segment], cut_s: float) -> list[Segment]:
    """`before` and `after` both contain the speech right after `cut_s`: keep it once."""
    overlap_s = before[-1].end - cut_s
    if not after or overlap_s <= 0:
        return before + after
    # Only the text around the cut is compared. A segment that ended before the cut can't be double.
    tail = [i for i, s in enumerate(before) if s.end > cut_s]
    head = [i for i, s in enumerate(after) if s.start < before[-1].end]
    if not tail or not head:
        return before + after
    left, left_map = _letters(before, tail)
    right, right_map = _letters(after, head)
    limit = int((overlap_s + 1) * CHARS_PER_SECOND)
    left_from = max(0, len(left) - limit)
    match = SequenceMatcher(None, left, right, autojunk=False).find_longest_match(
        left_from, len(left), 0, min(len(right), limit)
    )
    left_rest = len(left) - (match.a + match.size)
    if match.size < MIN_MATCH_CHARS or left_rest > MAX_EDGE_CHARS or match.b > MAX_EDGE_CHARS:
        return before + after  # not the same words: losing speech would be worse than a repetition
    # Keep the match on the left side, cut what follows it; on the right, drop up to its end.
    last_seg, last_char = left_map[match.a + match.size - 1]
    kept = before[: last_seg + 1]
    kept[-1] = kept[-1].model_copy(update={"text": _with_punctuation(kept[-1].text, last_char)})
    seg, char = right_map[match.b + match.size - 1]
    rest_text = after[seg].text[char + 1 :].lstrip(" .,!?。…")
    rest = after[seg + 1 :]
    if _VISIBLE.search(rest_text):
        remaining = after[seg]
        rest = [remaining.model_copy(update={"start": max(remaining.start, kept[-1].end), "text": rest_text}), *rest]
        if rest[0].end < rest[0].start:
            rest[0] = rest[0].model_copy(update={"end": rest[0].start})
    return kept + rest


def _letters(segments: Sequence[Segment], indexes: Sequence[int]) -> tuple[str, list[tuple[int, int]]]:
    """Letters and digits only (spacing and punctuation differ between two transcriptions of the
    same words), plus where each of them came from: (segment index, character index)."""
    letters: list[str] = []
    origin: list[tuple[int, int]] = []
    for i in indexes:
        for j, ch in enumerate(segments[i].text):
            if _VISIBLE.match(ch):
                letters.append(ch.lower())
                origin.append((i, j))
    return "".join(letters), origin


def _with_punctuation(text: str, last_char: int) -> str:
    end = last_char + 1
    while end < len(text) and not _VISIBLE.match(text[end]) and not text[end].isspace():
        end += 1
    return text[:end]
