"""Masking: what must be gone BEFORE any AI call, for job seekers and (stricter) for HR."""

import pytest

from core.career.privacy import mask_resume, mask_text, mentions_protected
from core.career.reading import read_file
from core.ingestion.errors import UnsupportedFileError
from core.ingestion.safety import ParseLimits
from tests.fixtures import make_career as m

pytestmark = pytest.mark.anyio
FILES = {
    "backend.pdf": (m.backend_pdf(), ["홍길동", "010-1234-5678", "gildong@example.com", "949915-1234567", "1994.03.15", "만 32세", "가상로 12", "홍판서", "춘섬"],
                    ["미혼", "강원 가상시", "무교", "서울가상대학교", "2013.03"]),
    "frontend.docx": (m.frontend_docx(), ["김가상", "010-9876-5432", "gasang@example.com", "1998년 7월"], ["기혼", "부산견본대학교", "2017.03 ~ 2022"]),
    "ai.hwpx": (m.ai_hwpx(), ["이견본", "010-5555-0000", "gyeonbon@example.com", "1990-11-21", "만 36세"], ["육군", "대전가상대학교", "2016.03"]),
    "english.pdf": (m.english_pdf(), ["Jane Sample", "jane.sample@example.com", "010-2222-3333", "sample-jane", "1995-05-05"],
                    ["Exampleland", "Single", "Example State University", "2014"]),
}  # fmt: skip


@pytest.mark.parametrize("filename", FILES)
async def test_personal_data_is_gone_and_the_work_is_still_there(filename: str) -> None:
    data, personal, protected = FILES[filename]
    doc = await read_file(data, filename, ParseLimits())
    seeker, hr = mask_resume(doc, blind=False), mask_resume(doc, blind=True)
    open_text, blind_text = ("\n".join(line.text for line in r.lines) for r in (seeker, hr))
    assert not [x for x in personal if x in open_text]
    assert not [x for x in personal + protected if x in blind_text]
    assert "Python" in blind_text or "파이썬" in blind_text
    assert seeker.identity.name == hr.identity.name and seeker.identity.name in personal  # kept aside, for "reveal"
    assert {"name", "contact"} <= set(hr.removed)
    assert all(len(kind) < 20 and not any(x in kind for x in personal) for kind in hr.removed)  # kinds, never values


async def test_a_scanned_resume_is_refused() -> None:
    """We could only read it with a vision model, so the name would leave before it can be removed."""
    with pytest.raises(UnsupportedFileError):
        await read_file(m.scanned_pdf(), "scan.pdf", ParseLimits())


@pytest.mark.parametrize("text", [
    "주민등록번호 949915-1234567", "주민번호:9499151234567", "생년월일: 1994년 3월 15일", "1994.03.15 생", "연락처 010 1234 5678",
    "휴대폰: +82-10-1234-5678", "메일 gildong@example.com", "주소: 서울특별시 가상구 가상로 12 101동 1002호",
])  # fmt: skip
def test_formats_of_personal_data(text: str) -> None:
    masked = mask_text(text)
    assert not [d for d in ("949915", "1234567", "1994", "5678", "gildong", "가상로") if d in masked], masked


def test_work_data_that_looks_personal_stays() -> None:
    text = "2021.03 ~ 2024.08 주문 조회 시간을 800ms에서 120ms로 줄였습니다. 하루 30만 건, 팀원 4명"
    assert mask_text(text, blind=True) == text


@pytest.mark.parametrize(("text", "expected"), [
    ("30대 남성 지원자입니다.", True), ("The applicant is a married woman.", True), ("서울 출신입니다.", True),
    ("20대 우대", True), ("95년생", True),
    ("Python으로 API를 개발했습니다.", False), ("서버 30대를 운영했습니다.", False), ("Three years of backend experience.", False), ("고객 관리 시스템을 만들었습니다.", False),
])  # fmt: skip
def test_mentions_protected(text: str, expected: bool) -> None:
    assert mentions_protected(text) is expected
