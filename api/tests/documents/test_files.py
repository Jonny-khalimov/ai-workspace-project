"""Upload helpers: NFC names, safe storage names, checksums, size limit."""

import io
import unicodedata

import pytest
from fastapi import HTTPException, UploadFile

from apps.documents.files import display_title, normalize_filename, safe_storage_name, sha256_hex
from apps.documents.router import _read_limited

pytestmark = pytest.mark.anyio


def test_nfd_filename_from_macos_becomes_nfc() -> None:
    nfd = unicodedata.normalize("NFD", "한글.hwp")
    assert nfd != "한글.hwp"  # looks the same, different code points
    assert len(nfd) > len("한글.hwp")
    assert normalize_filename(nfd) == "한글.hwp"
    assert display_title(nfd) == "한글"


def test_folder_parts_are_dropped() -> None:
    assert normalize_filename("../../etc/연차.pdf") == "연차.pdf"
    assert normalize_filename("C:\\Users\\kim\\보고서.docx") == "보고서.docx"
    assert normalize_filename("") == "document"


def test_safe_storage_name_is_ascii_and_keeps_type() -> None:
    assert safe_storage_name("한글.hwp", "hwp") == "document.hwp"
    assert safe_storage_name("연차 규정(2024) final.pdf", "pdf") == "2024-final.pdf"
    assert safe_storage_name("Report Q3.docx", "docx") == "Report-Q3.docx"
    assert safe_storage_name("x" * 300 + ".pdf", "pdf") == "x" * 80 + ".pdf"


def test_checksum_is_sha256_hex() -> None:
    assert sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


async def test_size_limit_stops_reading() -> None:
    upload = UploadFile(io.BytesIO(b"x" * 2_000_000), filename="big.pdf")
    with pytest.raises(HTTPException) as exc:
        await _read_limited(upload, max_bytes=1_000_000)
    assert exc.value.status_code == 413

    ok = UploadFile(io.BytesIO(b"x" * 1000), filename="small.pdf")
    assert len(await _read_limited(ok, max_bytes=1_000_000)) == 1000


# --- garbled Korean names -----------------------------------------------------------

KOREAN = "(붙임1)_2023학년도_2학기_중간평가_시행_계획_(1).hwp"


def test_utf8_read_as_latin1_is_repaired() -> None:
    garbled = KOREAN.encode("utf-8").decode("latin-1")  # what older sites + browsers produce
    assert garbled.startswith("(ë¶\x99ì")
    assert normalize_filename(garbled) == KOREAN


def test_garbled_name_saved_by_macos_in_nfd_is_repaired() -> None:
    # macOS stores the garbled "ë" as "e" + combining diaeresis; browsers upload it like that.
    garbled_nfd = unicodedata.normalize("NFD", KOREAN.encode("utf-8").decode("latin-1"))
    assert "̈" in garbled_nfd
    assert normalize_filename(garbled_nfd) == KOREAN


def test_utf8_read_as_cp1252_is_repaired() -> None:
    assert normalize_filename("한글 문서.hwp".encode("utf-8").decode("cp1252")) == "한글 문서.hwp"


def test_percent_encoded_name_is_decoded() -> None:
    assert normalize_filename("%EB%88%84%EB%A6%AC%20%EB%B3%B4%EB%8F%84%EC%9E%90%EB%A3%8C.hwp") == "누리 보도자료.hwp"


@pytest.mark.parametrize(
    "name",
    ["café résumé.pdf", "Report_Q3 (final).docx", "100% 완료 보고서.pdf", "누리 보도자료.hwp", "naïve über.xlsx"],
)
def test_normal_names_are_left_alone(name: str) -> None:
    assert normalize_filename(name) == unicodedata.normalize("NFC", name)
