import io
import re
import zipfile
from datetime import date
from uuid import uuid4

from docx import Document

from apps.meetings.content import ActionRow, MeetingContent, build_chunks, build_document
from apps.meetings.export import minutes_docx, minutes_email
from apps.meetings.minutes import Decision, Minutes, NextMeeting, Topic
from core.audio.models import SpokenSegment
from core.rag.citations import citation_for
from core.rag.prompt import PromptSource
from core.retrieval.meeting import MeetingRef
from core.translation.structure import parse_table

CONTENT = MeetingContent(
    meeting_id=uuid4(), title="주간 회의", meeting_date=date(2026, 12, 10), language="ko",
    minutes=Minutes(overview="예산 논의", attendees=["김민수"], agenda=["예산"],
                    discussion=[Topic(topic="예산", points=["3000만 원 필요"], refs=[1])],
                    decisions=[Decision(text="예산 승인", refs=[2])],
                    next_meeting=NextMeeting(text="다음 주 월요일", date=date(2026, 12, 14), time="15:00")),
    actions=[ActionRow("김민수", "예산안 | 작성", date(2026, 12, 18), False, [2])],
    segments=[SpokenSegment(start=i * 60, end=i * 60 + 50, text="가" * 200, speaker="화자 1") for i in range(6)],
)


def test_chunks_know_their_time_in_the_recording() -> None:
    chunks = build_chunks(CONTENT)
    by_section = {c.heading_path[1]: c for c in chunks}
    assert by_section["결정 사항"].start_s == 120 and by_section["개요"].start_s is None
    transcript = [c for c in chunks if c.heading_path[1] == "녹취록"]
    assert [c.start_s for c in transcript] == [0, 120, 240]
    assert transcript[1].content.startswith("[02:00] 화자 1: ")
    assert {c.meeting_id for c in chunks} == {str(CONTENT.meeting_id)}
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_a_citation_keeps_the_moment() -> None:
    moment = MeetingRef.from_metadata({"meeting_id": str(CONTENT.meeting_id), "meeting_date": "2026-12-10", "start_s": 754})
    source = PromptSource(n=1, chunk_id=uuid4(), document_id=uuid4(), document_title="회의 12/10 · 주간 회의", heading_path=[],
                          page_start=None, page_end=None, content="x", meeting=moment)
    assert citation_for(source, 1).model_dump(mode="json")["meeting"] == {
        "meeting_id": str(CONTENT.meeting_id), "meeting_date": "2026-12-10", "start_s": 754.0}
    assert MeetingRef.from_metadata({"overlap_chars": 0}) is None  # a document


def test_the_document_for_translation_has_a_real_table() -> None:
    document = build_document(CONTENT)
    table = next(b for b in document.blocks if b.type == "table")
    assert parse_table(table.text) is not None
    assert [b.order for b in document.blocks] == list(range(len(document.blocks)))


def test_word_export() -> None:
    data = minutes_docx(CONTENT)
    doc = Document(io.BytesIO(data))
    headings = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
    assert headings == ["1. 개요", "2. 안건", "3. 논의 내용", "4. 결정 사항", "5. 액션 아이템", "6. 다음 회의"]
    assert [c.text for c in doc.tables[1].rows[1].cells] == ["1", "김민수", "예산안 | 작성", "2026-12-18", "진행 중"]
    styles = zipfile.ZipFile(io.BytesIO(data)).read("word/styles.xml").decode()
    assert re.search(r'w:eastAsia="맑은 고딕"', styles)


def test_email_text() -> None:
    subject, body = minutes_email(CONTENT)
    assert subject == "[회의록] 주간 회의 (2026-12-10)"
    assert "■ 액션 아이템\n- 김민수: 예산안 | 작성 (기한: 2026-12-18, 진행 중)" in body
