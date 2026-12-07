"""Offline parser tests: every format -> the shared ParsedDocument shape, Korean intact."""

import shutil
import struct
from pathlib import Path

import olefile
import pymupdf
import pytest

from core.ingestion.cleanup import clean_text, is_page_number, markdown_table, repeated_lines
from core.ingestion.errors import EncryptedDocumentError, ParseError
from core.ingestion.models import ParsedDocument
from core.ingestion.registry import parse_document
from tests.fixtures.make_fixtures import make_docx, make_hwpx, make_pdf, make_xlsx

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
TABLE_ROW = "| 1년 이상 | 15일 | 80% 이상 출근 시 |"


def types_of(doc: ParsedDocument) -> set[str]:
    return {b.type for b in doc.blocks}


# --- PDF -------------------------------------------------------------------------


def test_pdf_pages_headings_table_and_footer_removed() -> None:
    doc = parse_document(make_pdf(), "pdf", "연차휴가")
    assert doc.page_count == 2
    assert types_of(doc) == {"heading", "paragraph", "table"}
    assert doc.blocks[0].type == "heading" and doc.blocks[0].text == "연차휴가 운영 지침"

    table = next(b for b in doc.blocks if b.type == "table")
    assert table.page_number == 1
    assert table.text.startswith("| 구분 | 연차 일수 | 비고 |\n| --- | --- | --- |")
    assert TABLE_ROW in table.text
    assert table.section_title == "1. 연차 발생 기준"

    page2 = [b for b in doc.blocks if b.page_number == 2]
    assert page2[0].text == "2. 연차 사용 절차"
    assert "연차는 사용 3일 전까지 팀장에게 신청해야 합니다." in doc.text
    # The repeated footer and the "- 1 -" page numbers are gone.
    assert "AI Workspace 샘플 문서" not in doc.text
    assert "- 1 -" not in doc.text
    assert doc.warnings == []


def test_pdf_blank_page_is_marked_possibly_scanned() -> None:
    pdf = pymupdf.open(stream=make_pdf(), filetype="pdf")
    pdf.new_page()  # page 3: no text at all (like a scanned image)
    doc = parse_document(pdf.tobytes(), "pdf", "scan")
    assert doc.page_count == 3
    assert any("3" in w and "scanned" in w for w in doc.warnings)


def test_pdf_damaged() -> None:
    with pytest.raises(ParseError):
        parse_document(b"%PDF-1.7 this is not really a pdf", "pdf", "broken")


# --- DOCX ------------------------------------------------------------------------


def test_docx_headings_sections_table_lists_in_order() -> None:
    doc = parse_document(make_docx(), "docx", "연차휴가")
    assert [b.type for b in doc.blocks] == [
        "heading", "paragraph", "heading", "table", "paragraph", "heading", "list", "list",
    ]
    table = doc.blocks[3]
    assert TABLE_ROW in table.text
    assert table.section_title == "연차 발생 기준"
    assert doc.blocks[6].section_title == "연차 사용 절차"
    assert [b.order for b in doc.blocks] == list(range(8))


# --- XLSX ------------------------------------------------------------------------


def test_xlsx_one_section_per_sheet_and_empty_rows_split_tables() -> None:
    doc = parse_document(make_xlsx(), "xlsx", "연차현황")
    assert doc.page_count == 2
    sheets = [b.text for b in doc.blocks if b.type == "heading"]
    assert sheets == ["연차현황", "휴가규정"]
    first_sheet_tables = [b for b in doc.blocks if b.type == "table" and b.section_title == "연차현황"]
    assert len(first_sheet_tables) == 2  # split by the empty row
    assert "| 이준호 | 인사팀 | 7 |" in first_sheet_tables[0].text  # 7.0 -> 7
    assert "| 승인권자 | 팀장 |" in doc.text


# --- HWPX ------------------------------------------------------------------------


def test_hwpx_style_heading_paragraphs_table_list() -> None:
    doc = parse_document(make_hwpx(), "hwpx", "연차휴가")
    assert [b.type for b in doc.blocks] == ["heading", "paragraph", "paragraph", "table", "list"]
    assert doc.blocks[0].text == "연차휴가 운영 지침"  # heading via the "개요 1" style
    assert TABLE_ROW in doc.blocks[3].text
    assert all(b.section_title == "연차휴가 운영 지침" for b in doc.blocks)


# --- HWP (real files from hwp.js, see FIXTURES_NOTICE.md) -------------------------


def test_hwp_press_release() -> None:
    doc = parse_document((FIXTURES / "sample.hwp").read_bytes(), "hwp", "누리")
    assert doc.blocks
    assert "누리" in doc.text
    assert "과학기술정보통신부" in doc.text
    assert {"table", "list", "paragraph"} <= types_of(doc)
    header_table = doc.blocks[0]
    assert header_table.type == "table" and "보도일시" in header_table.text
    assert any(b.type == "list" and b.text.startswith("□ 과학기술정보통신부") for b in doc.blocks)


def test_hwp_report_template() -> None:
    doc = parse_document((FIXTURES / "sample-report.hwp").read_bytes(), "hwp", "리포트")
    assert doc.blocks
    assert "서론" in doc.text
    assert "결론" in doc.text
    assert any(b.type == "table" and "과목명" in b.text for b in doc.blocks)


def test_hwp_encrypted_or_distribution_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "protected.hwp"
    shutil.copy(FIXTURES / "sample.hwp", path)
    with olefile.OleFileIO(str(path), write_mode=True) as ole:
        header = bytearray(ole.openstream("FileHeader").read())
        flags = struct.unpack_from("<I", header, 36)[0] | 0x4  # set the "distribution document" bit
        struct.pack_into("<I", header, 36, flags)
        ole.write_stream("FileHeader", bytes(header))
    with pytest.raises(EncryptedDocumentError, match="배포용"):
        parse_document(path.read_bytes(), "hwp", "protected")


# --- cleanup helpers ---------------------------------------------------------------


def test_clean_text_nfc_and_spaces_keeps_korean_punctuation() -> None:
    nfd = "한글　  문서「인용」…"
    import unicodedata

    assert clean_text(unicodedata.normalize("NFD", nfd)) == "한글 문서「인용」…"


def test_markdown_table_drops_empty_rows_and_columns_and_escapes_pipes() -> None:
    md = markdown_table([["이름", "", "메모"], ["", "", ""], ["김|민지", None, "줄\n바꿈"]])
    assert md == "| 이름 | 메모 |\n| --- | --- |\n| 김\\|민지 | 줄 바꿈 |"


def test_page_numbers_and_repeated_headers() -> None:
    assert all(is_page_number(s) for s in ["3", "- 3 -", "3 / 10", "Page 3", "3쪽"])
    assert not is_page_number("3일 전까지 신청")
    pages = [["회사 보고서", "본문 A", "- 1 -"], ["회사 보고서", "본문 B", "- 2 -"]]
    assert "회사 보고서" in repeated_lines(pages)
