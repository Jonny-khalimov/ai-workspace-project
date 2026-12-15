"""Detect the REAL audio type from the first bytes, never from the file name.

  WAV   "RIFF" .... "WAVE"
  OGG   "OggS"
  WEBM  EBML header 1A 45 DF A3 with the doc type "webm" (Matroska .mkv has the same header)
  M4A   "ftyp" at byte 4 (the MP4 container)
  MP3   an "ID3" tag, or an MPEG audio frame: 11 set bits, layer III
"""

from core.audio.models import AudioFormat

HEAD_BYTES = 4096  # enough for every check below


def detect_audio(head: bytes) -> AudioFormat | None:
    """The real format, or None if it is none of the allowed ones."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm" if b"webm" in head[:64] else None
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and head[1] & 0x06 == 0x02:
        return "mp3"
    return None
