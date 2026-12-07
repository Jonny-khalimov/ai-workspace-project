"""Real type detection from the bytes (magic bytes), not the file name."""

import io
import zipfile
from pathlib import Path

import pytest

from core.ingestion.detect import check_file, detect_type
from core.ingestion.errors import UnsupportedFileError
from tests.fixtures.make_fixtures import make_docx, make_hwpx, make_pdf, make_xlsx

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_detects_every_supported_type() -> None:
    assert detect_type(make_pdf()) == "pdf"
    assert detect_type(make_docx()) == "docx"
    assert detect_type(make_xlsx()) == "xlsx"
    assert detect_type(make_hwpx()) == "hwpx"
    assert detect_type((FIXTURES / "sample.hwp").read_bytes()) == "hwp"


def test_pdf_named_file_that_is_really_a_zip_is_rejected() -> None:
    with pytest.raises(UnsupportedFileError, match="actually a DOCX"):
        check_file(make_docx(), "report.pdf")


def test_plain_zip_named_docx_is_rejected() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("hello.txt", "not a word file")
    with pytest.raises(UnsupportedFileError, match="not a valid DOCX"):
        check_file(out.getvalue(), "report.docx")


def test_random_bytes_and_unsupported_extensions() -> None:
    with pytest.raises(UnsupportedFileError, match="not a valid PDF"):
        check_file(b"hello world", "notes.pdf")
    with pytest.raises(UnsupportedFileError, match="not supported"):
        check_file(make_pdf(), "notes.txt")
    with pytest.raises(UnsupportedFileError, match="not supported"):
        check_file(make_pdf(), "no_extension")


def test_extension_is_case_insensitive() -> None:
    assert check_file((FIXTURES / "sample.hwp").read_bytes(), "보도자료.HWP") == "hwp"
