"""Test audio without ffmpeg: an Ffmpeg that reads the WAV files of make_fixtures.make_wav with `wave`."""

import wave
from pathlib import Path

from core.audio.ffmpeg import Ffmpeg
from core.audio.models import AudioFormat
from tests.fixtures.make_fixtures import make_wav

__all__ = ["WavFfmpeg", "make_wav"]


class WavFfmpeg(Ffmpeg):
    """Same methods, only for WAV input, no program needed."""

    async def to_speech(self, source: Path, audio_format: AudioFormat, target: Path, *, max_seconds: float) -> float:
        assert audio_format == "wav"
        target.write_bytes(source.read_bytes())
        with wave.open(str(target), "rb") as file:
            return file.getnframes() / file.getframerate()

    async def cut(self, source: Path, start_s: float, end_s: float, target: Path) -> None:
        target.write_bytes(b"piece")

    async def cut_small(self, source: Path, start_s: float, end_s: float, target: Path) -> None:
        target.write_bytes(b"window")
