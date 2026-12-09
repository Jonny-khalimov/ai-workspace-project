"""Pick the parser for a detected file type. Adding a format = one parser + one line here."""

import logging

from core.ingestion.base import Parser
from core.ingestion.errors import IngestionError, ParseError
from core.ingestion.isolation import run_isolated
from core.ingestion.models import FileType, ParsedDocument
from core.ingestion.parsers.docx import DocxParser
from core.ingestion.parsers.hwp import HwpParser
from core.ingestion.parsers.hwpx import HwpxParser
from core.ingestion.parsers.pdf import PdfParser
from core.ingestion.parsers.xlsx import XlsxParser
from core.ingestion.safety import ParseLimits, check_limits

logger = logging.getLogger(__name__)

PARSERS: dict[FileType, Parser] = {
    "pdf": PdfParser(),
    "docx": DocxParser(),
    "xlsx": XlsxParser(),
    "hwp": HwpParser(),
    "hwpx": HwpxParser(),
}


def parse_document(data: bytes, file_type: FileType, title: str) -> ParsedDocument:
    """Parse bytes of an already-detected type. CPU work: call it in a thread.

    Raises IngestionError with a user-friendly message; unexpected library errors
    are logged in full and turned into a generic ParseError.
    """
    parser = PARSERS[file_type]
    try:
        parsed = parser.parse(data, title)
    except IngestionError:
        raise
    except Exception as exc:
        logger.exception("parse_failed file_type=%s", file_type)
        raise ParseError(
            f"We couldn't read this {file_type.upper()} file. It may be damaged or use an unsupported feature."
        ) from exc
    if not parsed.blocks and not parsed.warnings:
        parsed.warnings.append("No text was found in this file.")
    return parsed


def parse_checked(data: bytes, file_type: FileType, title: str, limits: ParseLimits) -> str:
    """Safety limits, then parse. Runs INSIDE the parser process; returns JSON (cheap to pass back)."""
    check_limits(data, file_type, limits)
    return parse_document(data, file_type, title).model_dump_json()


async def parse_isolated(data: bytes, file_type: FileType, title: str, limits: ParseLimits, max_workers: int = 2) -> ParsedDocument:
    """What the API uses: limits + parsing in a separate process with a timeout and a memory cap."""
    result = await run_isolated(
        parse_checked, data, file_type, title, limits,
        timeout_s=limits.timeout_s, memory_mb=limits.memory_mb, max_workers=max_workers,
    )
    return ParsedDocument.model_validate_json(result)
