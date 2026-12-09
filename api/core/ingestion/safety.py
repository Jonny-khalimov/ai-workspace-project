"""Size and structure limits checked BEFORE a file is parsed.

ZIP-based formats (DOCX, XLSX, HWPX)
  A "zip bomb" is a small file that unpacks to gigabytes (42.zip: 42 KB -> 4.5 PB) and fills
  the memory or disk of whoever opens it. We read only the ZIP's table of contents (cheap) and
  refuse the file if
    - it has too many entries,
    - the total unpacked size is too big, or
    - an entry (or the whole file) is compressed far more than real documents ever are.
  The sizes in the table of contents could lie, but Python's zipfile never unpacks more than the
  declared size of an entry (it stops and fails the CRC check), so the declared size is a real cap.

PDF
  Too many pages -> refused (each page costs time and memory); password-protected -> clear error.
"""

import io
import zipfile
from dataclasses import dataclass

import pymupdf

from app.config import Settings
from core.ingestion.errors import EncryptedDocumentError, FileLimitError, ParseError
from core.ingestion.models import FileType

ZIP_TYPES: frozenset[FileType] = frozenset({"docx", "xlsx", "hwpx"})
MB = 1024 * 1024
# Small entries can be compressed a lot (a 2 KB XML of repeated tags); only judge bigger ones.
RATIO_MIN_ENTRY_BYTES = 1 * MB


@dataclass(frozen=True)
class ParseLimits:
    zip_max_uncompressed_bytes: int = 200 * MB
    zip_max_entries: int = 3000
    zip_max_ratio: int = 100
    pdf_max_pages: int = 500
    timeout_s: float = 60.0
    memory_mb: int = 1536

    @classmethod
    def from_settings(cls, s: Settings) -> "ParseLimits":
        return cls(
            zip_max_uncompressed_bytes=s.zip_max_uncompressed_mb * MB,
            zip_max_entries=s.zip_max_entries,
            zip_max_ratio=s.zip_max_ratio,
            pdf_max_pages=s.pdf_max_pages,
            timeout_s=s.parse_timeout_s,
            memory_mb=s.parse_memory_mb,
        )


def check_zip(data: bytes, limits: ParseLimits) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ParseError("This file is damaged and could not be opened.") from exc

    if len(infos) > limits.zip_max_entries:
        raise FileLimitError(
            f"This file has too many internal parts ({len(infos):,}; the limit is {limits.zip_max_entries:,})."
        )
    if any(i.flag_bits & 0x1 for i in infos):
        raise EncryptedDocumentError("This file is password-protected. Upload an unprotected copy.")
    total = sum(i.file_size for i in infos)
    if total > limits.zip_max_uncompressed_bytes:
        raise FileLimitError(
            f"This file unpacks to {total / MB:,.0f} MB; the limit is {limits.zip_max_uncompressed_bytes / MB:,.0f} MB."
        )
    compressed = sum(i.compress_size for i in infos)
    suspicious = any(
        i.file_size >= RATIO_MIN_ENTRY_BYTES and i.file_size > limits.zip_max_ratio * max(i.compress_size, 1)
        for i in infos
    ) or (total >= RATIO_MIN_ENTRY_BYTES and total > limits.zip_max_ratio * max(compressed, 1))
    if suspicious:
        raise FileLimitError(
            "This file is compressed far more than normal documents (it looks like a 'zip bomb') and was refused."
        )


def check_pdf(data: bytes, limits: ParseLimits) -> None:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise ParseError("This PDF is damaged and could not be opened.") from exc
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise EncryptedDocumentError("This PDF is password-protected. Upload an unprotected copy.")
        if doc.page_count > limits.pdf_max_pages:
            raise FileLimitError(
                f"This PDF has {doc.page_count:,} pages; the limit is {limits.pdf_max_pages:,}. "
                "Split it into smaller files."
            )


def check_limits(data: bytes, file_type: FileType, limits: ParseLimits) -> None:
    """Raise an IngestionError (with a message for the user) if the file is over a limit."""
    if file_type in ZIP_TYPES:
        check_zip(data, limits)
    elif file_type == "pdf":
        check_pdf(data, limits)
