"""Offline chunker tests: structure first, sentence-safe cuts, tables, merge, overlap."""

import re
from functools import cache
from pathlib import Path

import pytest

from core.ingestion.chunking import Chunk, ChunkSettings, build_embedding_text, chunk_document, estimate_tokens
from core.ingestion.chunking.legal import article_marker, structure_marker
from core.ingestion.chunking.sentences import split_sentences
from core.ingestion.models import Block, ParsedDocument
from core.ingestion.registry import parse_document
from tests.fixtures.make_fixtures import LEAVE_TABLE, make_rules_docx, make_rules_pdf

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SETTINGS = ChunkSettings()


@cache
def parsed(name: str) -> ParsedDocument:
    if name == "rules.docx":
        return parse_document(make_rules_docx(), "docx", "취업규칙")
    if name == "rules.pdf":
        return parse_document(make_rules_pdf(), "pdf", "취업규칙")
    return parse_document((FIXTURES / name).read_bytes(), "hwp", name.removesuffix(".hwp"))


ALL = ["rules.docx", "rules.pdf", "sample.hwp", "sample-report.hwp"]


def doc_of(*blocks: tuple[str, str]) -> ParsedDocument:
    """Build a ParsedDocument from (type, text) pairs; headings get level 1."""
    return ParsedDocument(
        title="t",
        file_type="docx",
        blocks=[
            Block(type=t, text=x, order=i, metadata={"level": 1} if t == "heading" else {})  # type: ignore[arg-type]
            for i, (t, x) in enumerate(blocks)
        ],
    )


def body(chunk: Chunk) -> str:
    """Content without the leading overlap copied from the previous chunk."""
    return chunk.content[chunk.overlap_chars :]


# --- rule 2: sentence boundaries ------------------------------------------------------


@pytest.mark.parametrize("name", ALL)
def test_no_chunk_is_cut_inside_a_sentence(name: str) -> None:
    doc = parsed(name)
    units = set()
    for block in doc.blocks:
        if block.type == "paragraph":
            units.update(split_sentences(block.text))
        elif block.type == "list":
            units.add(block.text)
    for chunk in chunk_document(doc):
        if chunk.chunk_type == "table":
            last = chunk.content.rsplit("\n", 1)[-1]
            assert last.startswith("|") and last.endswith("|"), chunk.content  # ends at a whole row
            continue
        assert any(chunk.content.endswith(u) for u in units), f"#{chunk.chunk_index} ends mid-sentence"
        assert any(body(chunk).startswith(u) for u in units), f"#{chunk.chunk_index} starts mid-sentence"


def test_dates_and_decimals_are_not_sentence_ends() -> None:
    doc = parsed("sample.hwp")
    header_table = doc.blocks[0].text
    date_cell = re.search(r"2018\. 9\. 4\.\(화\)[^|]+", header_table)
    assert date_cell is not None
    assert split_sentences(date_cell.group(0).strip()) == [date_cell.group(0).strip()]

    decimal = next(b.text for b in doc.blocks if "1.5톤급" in b.text)
    assert any("1.5톤급" in s for s in split_sentences(decimal))
    chunks = chunk_document(doc)
    for chunk in chunks:  # no chunk starts or ends in the middle of the date or the number
        assert not chunk.content.rstrip().endswith(("2018.", "9.", "1."))
        assert not body(chunk).startswith(("9. 4.", "4.(화)", "5톤급"))
    assert any("2018. 9. 4.(화)" in c.content for c in chunks)
    assert any("1.5톤급" in c.content for c in chunks)


def test_straight_quotes_do_not_cause_a_mid_sentence_cut() -> None:
    text = '"직원"이란 근로계약을 체결한 사람을 말한다. "부서장"이란 관리자를 말한다.'
    assert split_sentences(text) == ['"직원"이란 근로계약을 체결한 사람을 말한다.', '"부서장"이란 관리자를 말한다.']


# --- rule 1: structure first, 제N조 -----------------------------------------------------


@pytest.mark.parametrize("name", ["rules.docx", "rules.pdf"])
def test_every_article_starts_a_new_chunk_with_a_nested_heading_path(name: str) -> None:
    chunks = chunk_document(parsed(name))
    starts = [c for c in chunks if c.chunk_type == "text" and article_marker(body(c))]
    labels = [c.heading_path[-1] for c in starts]
    assert labels[:3] == ["제1조(목적)", "제2조(적용범위)", "제3조(정의)"]
    assert len(starts) == 16  # 15 articles + 부칙 제1조

    for chunk in chunks:  # no chunk holds the start of a second article
        lines = body(chunk).split("\n")
        assert sum(bool(article_marker(line)) for line in lines) <= 1

    by_label = {c.heading_path[-1]: c for c in starts}
    assert by_label["제10조(연차휴가)"].heading_path == ["취업규칙", "제3장 휴가 및 경비", "제10조(연차휴가)"]
    assert by_label["제4조(근무시간)"].heading_path == ["취업규칙", "제2장 근무", "제4조(근무시간)"]
    assert by_label["제1조(시행일)"].heading_path == ["취업규칙", "부칙", "제1조(시행일)"]  # 부칙 closes 제3장


def test_long_article_is_split_inside_its_section() -> None:
    chunks = [c for c in chunk_document(parsed("rules.docx")) if c.heading_path[-1] == "제13조(경비 처리)"]
    assert len(chunks) >= 2
    assert all(c.char_count <= SETTINGS.max_chars for c in chunks)


def test_legal_markers() -> None:
    assert article_marker("제12조(연차휴가) ① 회사는") is not None
    assert article_marker("제12조의2(특별휴가) 회사는").label == "제12조의2(특별휴가)"  # type: ignore[union-attr]
    assert article_marker("제12조에 따라 지급한다.") is None  # a reference, not an article
    assert article_marker("제12조의 규정에도 불구하고") is None
    assert structure_marker("제3장 휴가 및 경비").label == "제3장 휴가 및 경비"  # type: ignore[union-attr]
    assert structure_marker("부칙") is not None
    assert structure_marker("제3장에서 정한 바에 따른다.") is None


# --- rule 3: lists ------------------------------------------------------------------------


def test_list_items_stay_together_with_their_intro() -> None:
    chunk = next(c for c in chunk_document(parsed("rules.docx")) if c.heading_path[-1] == "제7조(복무의무)")
    lines = chunk.content.split("\n")
    assert lines[0].startswith("제7조(복무의무)")
    assert [line[:2] for line in lines[1:]] == ["1.", "2.", "3.", "4.", "5."]


def test_long_list_is_split_between_items_never_inside() -> None:
    items = [("list", f"{i}. " + "항목 내용입니다 " * 12) for i in range(1, 15)]
    chunks = chunk_document(doc_of(("heading", "목록"), *items))
    assert len(chunks) > 1
    for chunk in chunks:
        for line in body(chunk).split("\n"):
            assert re.match(r"^\d+\. ", line), line  # every line is a whole item


# --- rule 4: tables ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["rules.docx", "rules.pdf"])
def test_big_table_is_split_by_rows_and_every_part_repeats_the_header(name: str) -> None:
    tables = [c for c in chunk_document(parsed(name)) if c.chunk_type == "table"]
    assert len(tables) >= 2
    header = "| 근속연수 | 연차 일수 | 비고 |"
    rows: list[str] = []
    for part in tables:
        lines = part.content.split("\n")
        assert part.context == "③ 근속연수별 연차 일수는 다음 표와 같다."  # caption: separate, not content
        assert lines[0] == header and lines[1].startswith("| ---")
        assert all(line.startswith("|") and line.endswith("|") for line in lines)
        assert len(part.context) + 1 + part.char_count <= SETTINGS.max_chars  # embedded together
        assert part.heading_path[-1] == "제10조(연차휴가)"
        rows += [line for line in lines[2:] if line != header]  # PDF repeats the header on page 2
    assert [r.split("|")[1].strip() for r in rows] == [row[0] for row in LEAVE_TABLE[1:]]


def test_small_table_stays_whole() -> None:
    table = "| 이름 | 부서 |\n| --- | --- |\n| 김민지 | 개발팀 |"
    chunks = chunk_document(doc_of(("heading", "표"), ("table", table)))
    assert [(c.chunk_type, c.content) for c in chunks] == [("table", table)]


def test_one_huge_row_stays_whole_in_its_own_part() -> None:
    header = "| 항목 | 내용 |\n| --- | --- |"
    huge = "| 긴 행 | " + "가" * 1200 + " |"
    table = f"{header}\n| a | b |\n{huge}\n| c | d |"
    parts = chunk_document(doc_of(("table", table)))
    assert any(huge in p.content and p.char_count > SETTINGS.max_chars for p in parts)
    assert all(p.content.startswith(header) for p in parts)


# --- rule 5: merging tiny chunks ----------------------------------------------------------


def test_tiny_chunks_merge_within_a_section_but_not_across_or_into_tables() -> None:
    long_sentence = "이 문장은 청크를 크게 만들기 위한 긴 문장입니다. " * 12
    chunks = chunk_document(
        doc_of(
            ("heading", "A"),
            ("paragraph", long_sentence),
            ("paragraph", "짧은 문장입니다."),  # tiny: merges into the previous chunk of section A
            ("table", "| x | y |\n| --- | --- |\n| 1 | 2 |"),
            ("heading", "B"),
            ("paragraph", "B의 짧은 문장입니다."),  # tiny but alone in section B: not merged into A
        )
    )
    assert [(c.chunk_type, c.heading_path) for c in chunks] == [
        ("text", ["t", "A"]),
        ("table", ["t", "A"]),
        ("text", ["t", "B"]),
    ]
    assert chunks[0].content.endswith("짧은 문장입니다.")
    assert chunks[2].content == "B의 짧은 문장입니다."


# --- rule 6: overlap -------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 2])
def test_overlap_is_exactly_n_sentences_within_a_section(n: int) -> None:
    sentences = [f"{i}번째 문장은 연차휴가와 경비 처리 기준을 설명하는 아주 긴 예시 문장입니다." for i in range(1, 40)]
    settings = ChunkSettings(overlap_sentences=n)
    chunks = chunk_document(
        doc_of(("heading", "A"), ("paragraph", " ".join(sentences)), ("heading", "B"), ("paragraph", " ".join(sentences))),
        settings,
    )
    for previous, chunk in zip(chunks, chunks[1:], strict=False):
        if chunk.heading_path != previous.heading_path:
            assert chunk.overlap_chars == 0  # never across sections
            continue
        expected = " ".join(split_sentences(body(previous))[-n:])
        assert chunk.content.startswith(expected + "\n")
        assert chunk.overlap_chars == len(expected) + 1
    assert any(c.overlap_chars for c in chunks)


def test_no_overlap_into_or_out_of_tables() -> None:
    chunks = chunk_document(parsed("rules.docx"))
    for previous, chunk in zip(chunks, chunks[1:], strict=False):
        if chunk.chunk_type == "table" or previous.chunk_type == "table":
            assert chunk.overlap_chars == 0


# --- rule 7 + sizes + determinism ------------------------------------------------------------


def test_headings_never_become_chunks() -> None:
    chunks = chunk_document(doc_of(("heading", "제목만 있는 장"), ("heading", "다음 장"), ("paragraph", "본문입니다.")))
    assert [(c.content, c.heading_path) for c in chunks] == [("본문입니다.", ["t", "다음 장"])]


@pytest.mark.parametrize("name", ALL)
def test_no_chunk_exceeds_max(name: str) -> None:
    assert all(c.char_count <= SETTINGS.max_chars for c in chunk_document(parsed(name)))


def test_a_single_sentence_longer_than_max_becomes_its_own_chunk() -> None:
    giant = "가" * 1500 + "다."
    chunks = chunk_document(doc_of(("paragraph", "앞 문장입니다."), ("paragraph", giant), ("paragraph", "뒤 문장입니다.")))
    # Never cut: the giant sentence is a chunk on its own (over max); the tiny neighbours
    # cannot merge with it (that would exceed max even more), so they stay separate.
    assert [c.content for c in chunks] == ["앞 문장입니다.", giant, "뒤 문장입니다."]


@pytest.mark.parametrize("name", ALL)
def test_deterministic(name: str) -> None:
    first = [c.model_dump() for c in chunk_document(parsed(name))]
    second = [c.model_dump() for c in chunk_document(parsed(name))]
    assert first == second
    assert [c["chunk_index"] for c in first] == list(range(len(first)))


def test_pdf_pages_and_metadata() -> None:
    chunks = chunk_document(parsed("rules.pdf"))
    assert chunks[0].page_start == 1
    assert max(c.page_end or 0 for c in chunks) == 3
    assert all(c.char_count == len(c.content) for c in chunks)
    assert all(c.block_orders == sorted(c.block_orders) and c.block_orders for c in chunks)


def test_embedding_text_and_token_estimate() -> None:
    chunk = Chunk(content="15일의 유급휴가를 준다.", chunk_type="text", heading_path=["취업규칙", "제3장 휴가", "제10조(연차휴가)"])
    assert build_embedding_text(chunk) == "[취업규칙 > 제3장 휴가 > 제10조(연차휴가)]\n15일의 유급휴가를 준다."
    table = Chunk(content="| a | b |\n| --- | --- |", chunk_type="table", heading_path=["규정"], context="다음 표와 같다.")
    assert build_embedding_text(table) == "[규정]\n다음 표와 같다.\n| a | b |\n| --- | --- |"
    assert estimate_tokens("연차휴가") == 4  # 1 per Hangul syllable
    assert estimate_tokens("abcd") == 2  # 1 per 2 other characters


def test_settings_are_validated() -> None:
    with pytest.raises(ValueError):
        ChunkSettings(min_chars=700, target_chars=600)


# --- follow-ups: title root, separate capped context, HWP headings, article merging ---------


@pytest.mark.parametrize("name", ALL)
def test_every_heading_path_starts_with_the_document_title(name: str) -> None:
    doc = parsed(name)
    for chunk in chunk_document(doc):
        assert chunk.heading_path[0] == doc.title
        assert chunk.heading_path.count(doc.title) == 1  # the title heading is not repeated


def test_press_release_without_headings_still_has_a_path() -> None:
    assert {tuple(c.heading_path) for c in chunk_document(parsed("sample.hwp"))} == {("sample",)}


def test_table_context_is_separate_and_capped() -> None:
    long_sentence = "이 표는 " + "근속연수에 따른 연차휴가 일수와 가산 기준을 자세히 설명하는 " * 6 + "자료이다."
    table = "| 연수 | 일수 |\n| --- | --- |\n| 1년 | 15일 |"
    [_, chunk] = chunk_document(doc_of(("paragraph", long_sentence), ("table", table)))
    assert chunk.chunk_type == "table" and chunk.content == table  # caption is NOT in the content
    assert chunk.context is not None and len(chunk.context) <= 150 and chunk.context.endswith("…")
    assert long_sentence.startswith(chunk.context[:-1])


def test_hwp_headings_from_font_size() -> None:
    headings = [b for b in parsed("sample-report.hwp").blocks if b.type == "heading"]
    texts = [h.text for h in headings]
    assert texts[0] == "리포트의 제목 두 줄로 작성"  # 53pt title, two lines joined into one heading
    assert "R E P O R T" in texts and "차 례" in texts
    assert {"01 서론 01", "02 본론 12", "03 결론 45"} <= set(texts)  # numbering pattern still works
    assert not any(t.startswith(("과목명", "담당교수", "학번")) for t in texts)  # bold labels are NOT headings
    assert [b for b in parsed("sample.hwp").blocks if b.type == "heading"] == []  # all body text is 15pt
    paths = [c.heading_path for c in chunk_document(parsed("sample-report.hwp"))]
    assert all(len(p) == len(set(p)) for p in paths)  # the title written twice is not nested in itself


def test_merge_small_articles_setting() -> None:
    doc = parsed("rules.docx")
    separate = chunk_document(doc, ChunkSettings())
    merged = chunk_document(doc, ChunkSettings(merge_small_articles=True))
    assert len(merged) < len(separate)
    first = merged[0]
    assert first.heading_path == ["취업규칙", "제1장 총칙", "제1조(목적) ~ 제3조(정의)"]
    assert first.content.startswith("제1조(목적)") and "\n제2조(적용범위)" in first.content
    for chunk in merged:
        assert chunk.char_count <= SETTINGS.max_chars
        chapters = {line for line in chunk.heading_path[1:2]}
        assert len(chapters) == 1  # never across chapters (장)
    assert [c.content for c in merged if c.chunk_type == "table"] == [c.content for c in separate if c.chunk_type == "table"]
    assert any(c.heading_path[-1] == "제1조(시행일)" and c.heading_path[1] == "부칙" for c in merged)  # 부칙 stays apart
