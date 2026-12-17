"""Photos and scans from strangers: check the real type and size, then decode and re-encode.

Re-encoding (always in the isolated parser process, see isolation.py) means that only PIXELS go
on to a model: no EXIF data (a phone writes the GPS position into a photo), no bytes hidden after
the image, and a broken file fails in the child process instead of in the API.

The pixel size is read from the header BEFORE decoding: a 100 KB PNG can claim 50,000 x 50,000
pixels and would need gigabytes of memory (a "decompression bomb").
"""

import struct
from typing import Literal

import pymupdf

from core.ingestion.errors import FileLimitError, ParseError, UnsupportedFileError

type ImageType = Literal["jpeg", "png"]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
# SOF markers hold height and width. C4, C8 and CC are in the same range but mean something else.
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
JPEG_QUALITY = 88


def detect_image(data: bytes) -> ImageType | None:
    """The real type, from the first bytes (the file name and the Content-Type can lie)."""
    if data.startswith(JPEG_MAGIC):
        return "jpeg"
    return "png" if data.startswith(PNG_MAGIC) else None


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from the header, without decoding. None = no readable header."""
    if data.startswith(PNG_MAGIC):
        return struct.unpack(">II", data[16:24]) if len(data) >= 24 and data[12:16] == b"IHDR" else None  # type: ignore[return-value]
    position = 2
    while data.startswith(JPEG_MAGIC) and position + 9 <= len(data):
        if data[position] != 0xFF:
            return None
        marker = data[position + 1]
        if marker == 0xFF:  # padding
            position += 1
        elif marker in _SOF:
            height, width = struct.unpack(">HH", data[position + 5 : position + 9])
            return width, height
        else:
            position += 2 + struct.unpack(">H", data[position + 2 : position + 4])[0]
    return None


def check_image(data: bytes, *, max_bytes: int, max_pixels: int) -> ImageType:
    """The cheap checks (no decoding). Raises an IngestionError with a message for the user."""
    kind = detect_image(data)
    if kind is None:
        raise UnsupportedFileError("Only JPEG and PNG images are accepted.")
    if len(data) > max_bytes:
        raise FileLimitError(f"An image is too large (max {max_bytes // (1024 * 1024)} MB).")
    size = image_size(data)
    if size is None or min(size) < 1:
        raise ParseError("This image is damaged and could not be opened.")
    if size[0] * size[1] > max_pixels:
        raise FileLimitError(f"An image has too many pixels (max {max_pixels // 1_000_000} million).")
    return kind


def clean_images(images: list[bytes]) -> list[bytes]:
    """Decode and re-encode as JPEG. Runs in the isolated process: call it through run_isolated."""
    result: list[bytes] = []
    for data in images:
        try:
            pixmap = pymupdf.Pixmap(data)
            if pixmap.alpha:
                pixmap = pymupdf.Pixmap(pixmap, 0)
            if pixmap.colorspace is None or pixmap.colorspace.n > 3:  # CMYK
                pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
            result.append(bytes(pixmap.tobytes("jpeg", jpg_quality=JPEG_QUALITY)))
        except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
            raise ParseError("This image is damaged and could not be opened.") from exc
    return result
