"""Offline: hostile files. Zip bombs, XXE / billion laughs, huge or encrypted PDFs, corrupted
files, and the parser process limits (timeout, memory, crash)."""

import io
import os
import re
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from core.ingestion.errors import (
    EncryptedDocumentError,
    FileLimitError,
    IngestionError,
    ParseError,
    ParseResourceError,
    ParseTimeoutError,
)
from core.ingestion.isolation import run_isolated_blocking
from core.ingestion.registry import parse_document, parse_isolated
from core.ingestion.safety import ParseLimits, check_limits, check_pdf, check_zip
from tests.fixtures.make_fixtures import MAKERS

pytestmark = pytest.mark.anyio
MB = 1024 * 1024
MARKER = "XXE-READ-MARKER-4f1d"  # text of the local file an XXE would try to read


# ---- helpers ------------------------------------------------------------------------------


def rezip(file_type: str, member: str, change: Callable[[str], str]) -> bytes:
    """Copy a real generated file (built in memory), with one XML part changed."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(MAKERS[file_type]())) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == member:
                data = change(data.decode()).encode()
            dst.writestr(info, data)
    return out.getvalue()


def with_doctype(xml: str, root: str, entities: str) -> str:
    """Put a DOCTYPE with `entities` right after the XML declaration (or at the start)."""
    doctype = f"<!DOCTYPE {root} [{entities}]>"
    match = re.match(r"<\?xml[^>]*\?>\s*", xml)
    return xml[: match.end()] + doctype + xml[match.end() :] if match else doctype + xml


def xxe(secret_file: Path) -> str:
    return f'<!ENTITY xxe SYSTEM "file://{secret_file}">'


LAUGHS = '<!ENTITY lol "lol">' + "".join(
    f'<!ENTITY lol{i} "{("&lol" + (str(i - 1) if i > 1 else "") + ";") * 10}">' for i in range(1, 10)
)

# (XML part, root element, text to replace with the entity, file type)
OFFICE_FILES = [
    ("Contents/section0.xml", "hs:sec", "연차휴가 운영 지침", "hwpx"),
    ("word/document.xml", "w:document", None, "docx"),
    ("xl/worksheets/sheet1.xml", "worksheet", "&#51060;&#47492;", "xlsx"),
]


def put_entity(xml: str, target: str | None, entity: str) -> str:
    if target is None:  # docx: the first text run
        return re.sub(r"<w:t(?: [^>]*)?>[^<]*</w:t>", f"<w:t>&{entity};</w:t>", xml, count=1)
    assert target in xml
    return xml.replace(target, f"&{entity};", 1)


def parsed_text(data: bytes, file_type: str) -> str:
    try:
        return parse_document(data, file_type, "test").model_dump_json()  # type: ignore[arg-type]
    except IngestionError:
        return ""  # refusing the file is also safe


# ---- XML attacks --------------------------------------------------------------------------


@pytest.mark.parametrize(("member", "root", "target", "file_type"), OFFICE_FILES)
def test_xxe_does_not_read_local_files(
    tmp_path: Path, member: str, root: str, target: str | None, file_type: str
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text(MARKER)
    data = rezip(file_type, member, lambda xml: put_entity(with_doctype(xml, root, xxe(secret)), target, "xxe"))
    assert MARKER not in parsed_text(data, file_type)


@pytest.mark.parametrize(("member", "root", "target", "file_type"), OFFICE_FILES)
def test_billion_laughs_is_not_expanded(
    member: str, root: str, target: str | None, file_type: str
) -> None:
    data = rezip(file_type, member, lambda xml: put_entity(with_doctype(xml, root, LAUGHS), target, "lol9"))
    started = time.monotonic()
    text = parsed_text(data, file_type)
    assert time.monotonic() - started < 10
    assert "lollollol" not in text  # 10^9 "lol"s would be ~3 GB


def test_every_xml_parse_in_our_parsers_uses_the_safe_parser() -> None:
    """A new `etree.fromstring(x)` without our parser would quietly re-open XXE."""
    root = Path(__file__).resolve().parents[2] / "core" / "ingestion"
    calls = [
        (path.name, line.strip())
        for path in root.rglob("*.py")
        for line in path.read_text().splitlines()
        if re.search(r"etree\.(fromstring|parse|XML)\(", line)
    ]
    assert calls, "expected at least the HWPX parser"
    assert all(re.search(r",\s*(_XML|SAFE_XML_PARSER)\)", line) for _, line in calls), calls


# ---- zip bombs ----------------------------------------------------------------------------


def make_zip(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return out.getvalue()


def test_zip_bomb_by_compression_ratio() -> None:
    bomb = make_zip({"word/document.xml": b"\0" * (20 * MB)})  # 20 MB of zeros -> ~20 KB
    assert len(bomb) < 100_000
    with pytest.raises(FileLimitError, match="zip bomb"):
        check_zip(bomb, ParseLimits())


def test_zip_bomb_by_total_size() -> None:
    big = make_zip({f"part{i}.xml": os.urandom(MB // 2) for i in range(4)})  # 2 MB, not compressible
    with pytest.raises(FileLimitError, match="unpacks to"):
        check_zip(big, ParseLimits(zip_max_uncompressed_bytes=1 * MB))


def test_zip_bomb_by_number_of_entries() -> None:
    many = make_zip({f"x/{i}.xml": b"<a/>" for i in range(50)})
    with pytest.raises(FileLimitError, match="too many internal parts"):
        check_zip(many, ParseLimits(zip_max_entries=20))


def test_normal_office_files_pass_the_zip_checks() -> None:
    for file_type in ("docx", "xlsx", "hwpx"):
        check_zip(MAKERS[file_type](), ParseLimits())


def test_corrupted_zip_is_a_clear_error() -> None:
    with pytest.raises(ParseError, match="damaged"):
        check_zip(b"PK\x03\x04" + os.urandom(200), ParseLimits())


# ---- PDFs ---------------------------------------------------------------------------------


def make_pdf(pages: int, **save: object) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    out = io.BytesIO()
    doc.save(out, **save)
    return out.getvalue()


def test_pdf_with_too_many_pages_is_refused() -> None:
    with pytest.raises(FileLimitError, match="501 pages"):
        check_pdf(make_pdf(501), ParseLimits())
    check_pdf(make_pdf(3), ParseLimits())


def test_encrypted_pdf_gives_a_clear_error() -> None:
    locked = make_pdf(1, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="1234", owner_pw="owner-5678")
    with pytest.raises(EncryptedDocumentError, match="password-protected"):
        check_limits(locked, "pdf", ParseLimits())


def test_corrupted_pdf_gives_a_clear_error() -> None:
    with pytest.raises(ParseError):
        check_pdf(b"%PDF-1.7\n" + os.urandom(500), ParseLimits())


# ---- process isolation --------------------------------------------------------------------
# Targets must be module-level functions: the child process imports them by name.


def _sleep_forever() -> None:
    time.sleep(3600)


def _eat_memory() -> int:
    # Random bytes, like a real decoded file (not one repeated byte that compresses to nothing).
    # On a busy Mac these pages are swapped out as fast as they are written; the watchdog must
    # still see them (it reads phys_footprint, not resident memory).
    hog = [os.urandom(16 * MB) for _ in range(600 // 16)]
    time.sleep(10)  # give the watchdog time to see it, even on a busy machine
    return len(hog)


def _crash() -> None:
    os._exit(3)  # like a segfault in a C library: no exception, the process is just gone


def _encrypted_error() -> None:
    raise EncryptedDocumentError("This PDF is password-protected. Upload an unprotected copy.")


@pytest.mark.slow  # Step 14: >1 s (second Kiwi model / child process); skipped by plain `pytest`
def test_isolated_parse_is_killed_after_the_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(ParseTimeoutError):
        run_isolated_blocking(_sleep_forever, (), timeout_s=2, memory_mb=512)
    assert time.monotonic() - started < 10


@pytest.mark.slow  # Step 14: >1 s (second Kiwi model / child process); skipped by plain `pytest`
def test_isolated_parse_is_stopped_over_the_memory_limit() -> None:
    with pytest.raises(ParseResourceError, match="too much memory"):
        run_isolated_blocking(_eat_memory, (), timeout_s=30, memory_mb=300)


def _ok() -> str:
    return "ok"


@pytest.mark.slow  # Step 14: >1 s (child process + 700 MB in the parent)
def test_a_big_parent_does_not_count_against_the_child_budget() -> None:
    """Regression (CI, Linux): the watchdog read ru_maxrss, the PEAK memory, which Linux carries
    from parent to child. A parent bigger than the budget (the API with Kiwi loaded, or pytest)
    made every child exit as "too much memory" at once."""
    parent_memory = [os.urandom(16 * MB) for _ in range(700 // 16)]  # resident in THIS process
    assert run_isolated_blocking(_ok, (), timeout_s=30, memory_mb=512) == "ok"
    assert len(parent_memory) > 0


def test_a_crashing_parser_does_not_take_the_api_down() -> None:
    with pytest.raises(ParseResourceError, match="stopped unexpectedly"):
        run_isolated_blocking(_crash, (), timeout_s=30, memory_mb=512)


def test_user_errors_cross_the_process_boundary() -> None:
    with pytest.raises(EncryptedDocumentError, match="password-protected"):
        run_isolated_blocking(_encrypted_error, (), timeout_s=30, memory_mb=512)


async def test_real_document_parses_in_the_child_process() -> None:
    data = MAKERS["docx"]()
    parsed = await parse_isolated(data, "docx", "연차휴가", ParseLimits(timeout_s=60, memory_mb=1024))
    assert "연차" in parsed.model_dump_json()
