"""Pick the parser for a detected file type. Adding a format = one parser + one line here."""

import logging

from core.ingestion.base import Parser
from core.ingestion.errors import IngestionError, ParseError
from core.ingestion.models import FileType, ParsedDocument
from core.ingestion.parsers.docx import DocxParser
from core.ingestion.parsers.hwp import HwpParser
from core.ingestion.parsers.hwpx import HwpxParser
from core.ingestion.parsers.pdf import PdfParser
from core.ingestion.parsers.xlsx import XlsxParser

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
