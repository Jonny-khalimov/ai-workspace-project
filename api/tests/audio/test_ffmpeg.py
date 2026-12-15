"""The real ffmpeg (CI installs it). Skipped on a machine without it; set FFMPEG_PATH to run them."""

import shutil
from pathlib import Path

import pytest

from app.config import get_settings
from core.audio.detect import detect_audio
from core.audio.ffmpeg import AudioError, Ffmpeg
from tests.audio.wav import make_wav

PROGRAM = get_settings().ffmpeg_path
pytestmark = [pytest.mark.anyio, pytest.mark.skipif(shutil.which(PROGRAM) is None, reason="ffmpeg is not installed")]


async def test_convert_and_cut(tmp_path: Path) -> None:
    ffmpeg, source, speech = Ffmpeg(PROGRAM), tmp_path / "in.wav", tmp_path / "speech.flac"
    source.write_bytes(make_wav(12))
    assert await ffmpeg.to_speech(source, "wav", speech, max_seconds=60) == pytest.approx(12, abs=0.1)
    assert speech.read_bytes()[:4] == b"fLaC"

    piece, window = tmp_path / "piece.flac", tmp_path / "window.ogg"
    await ffmpeg.cut(speech, 3, 8, piece)
    assert await ffmpeg.to_speech(source, "wav", tmp_path / "x.flac", max_seconds=5) == pytest.approx(6, abs=0.1)
    await ffmpeg.cut_small(speech, 0, 12, window)
    assert detect_audio(window.read_bytes()) == "ogg"


async def test_a_file_that_lies_about_its_type_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF\x00\x00\x00\x00WAVE" + b"not audio at all" * 20)
    with pytest.raises(AudioError) as err:
        await Ffmpeg(PROGRAM).to_speech(source, "wav", tmp_path / "out.flac", max_seconds=60)
    assert err.value.code in ("audio_unreadable", "audio_empty")


async def test_missing_program_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(AudioError) as err:
        await Ffmpeg("/no/such/ffmpeg").to_speech(tmp_path / "a", "wav", tmp_path / "b", max_seconds=1)
    assert err.value.code == "ffmpeg_missing"
