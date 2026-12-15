"""ffmpeg as a separate, short-lived process. The recording is untrusted input, so:

  * arguments are a list (no shell), and the input format is FORCED to the type we detected: a file
    that says it is a playlist or a subtitle list can't make ffmpeg open other files,
  * only local files are allowed as input (-protocol_whitelist file),
  * there is a time limit, and a wait that is cancelled kills the process.
"""

import asyncio
import re
from pathlib import Path

from core.audio.models import AudioFormat

_DEMUXERS: dict[AudioFormat, str] = {"m4a": "mp4", "mp3": "mp3", "wav": "wav", "webm": "matroska", "ogg": "ogg"}
_OUT_TIME = re.compile(rb"out_time_us=(\d+)")


class AudioError(Exception):
    """The recording can't be read. `code` is shown to the user as a translated reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Ffmpeg:
    def __init__(self, path: str = "ffmpeg", timeout_s: float = 300.0) -> None:
        self.path = path
        self.timeout_s = timeout_s

    async def to_speech(self, source: Path, audio_format: AudioFormat, target: Path, *, max_seconds: float) -> float:
        """Convert to 16 kHz mono FLAC (what Whisper works with; lossless and half the size of WAV).
        Returns the duration, measured by decoding: browser recordings have none in their header."""
        output = await self._run(
            "-protocol_whitelist", "file", "-f", _DEMUXERS[audio_format], "-i", str(source),
            "-vn", "-sn", "-dn", "-map", "0:a:0", "-ac", "1", "-ar", "16000",
            # One second more than allowed is enough to know that it is too long.
            "-t", f"{max_seconds + 1:.3f}", "-c:a", "flac", "-progress", "pipe:1", str(target),
        )
        times = _OUT_TIME.findall(output)
        duration = int(times[-1]) / 1_000_000 if times else 0.0
        if duration <= 0.1:
            raise AudioError("audio_empty", "the recording contains no sound")
        return duration

    async def cut(self, source: Path, start_s: float, end_s: float, target: Path) -> None:
        """One piece of the converted recording, for speech-to-text (FLAC)."""
        await self._run("-ss", f"{start_s:.3f}", "-i", str(source), "-t", f"{end_s - start_s:.3f}",
                        "-c:a", "flac", str(target))

    async def cut_small(self, source: Path, start_s: float, end_s: float, target: Path) -> None:
        """A small Opus file (about 11 MB per hour) for the model that listens to who speaks."""
        await self._run("-ss", f"{start_s:.3f}", "-i", str(source), "-t", f"{end_s - start_s:.3f}",
                        "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(target))

    async def _run(self, *args: str) -> bytes:
        try:
            process = await asyncio.create_subprocess_exec(
                self.path, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error", "-y", *args,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise AudioError("ffmpeg_missing", f"ffmpeg was not found at '{self.path}' (FFMPEG_PATH)") from exc
        try:
            async with asyncio.timeout(self.timeout_s):
                stdout, stderr = await process.communicate()
        except TimeoutError as exc:
            raise AudioError("audio_timeout", f"ffmpeg needed more than {self.timeout_s:.0f} s") from exc
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0:
            raise AudioError("audio_unreadable", stderr.decode("utf-8", "replace")[-300:].strip() or "ffmpeg failed")
        return stdout
