"""Data shapes of the audio core."""

from typing import Literal

from pydantic import BaseModel

type AudioFormat = Literal["m4a", "mp3", "wav", "webm", "ogg"]
# How the speakers were found: from the recording, only from the words, or not at all.
type SpeakerSource = Literal["audio", "text", "none"]

AUDIO_FORMATS: tuple[AudioFormat, ...] = ("m4a", "mp3", "wav", "webm", "ogg")
AUDIO_MIME_TYPES: dict[AudioFormat, str] = {
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
}


class Segment(BaseModel):
    """One phrase of the transcript; times are seconds from the start of the RECORDING."""

    start: float
    end: float
    text: str


class SpokenSegment(Segment):
    speaker: str = "화자 1"


def clock(seconds: float) -> str:
    """754.2 -> "12:34"; 3754 -> "1:02:34"."""
    total = max(0, int(seconds))
    hours, minutes, rest = total // 3600, total % 3600 // 60, total % 60
    return f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes:02d}:{rest:02d}"
