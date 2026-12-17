"""Draws the FICTIONAL lease documents: contract pages as JPEG "scans" and registry extracts as PDF.

    uv run python -m tests.fixtures.make_lease

The values come from core/llm/providers/fake_lease.py, so the pictures and the offline "reading" agree.
No real person, address or company: see the note there. The 주민등록번호 have an impossible month (99),
the phone numbers are examples, and the bank (가상은행) does not exist.
"""

from datetime import date
from pathlib import Path
from typing import Any

import pymupdf

from core.llm.providers.fake_lease import (
    RISKY_CLAUSES,
    RISKY_CONTRACT,
    RISKY_REGISTRY,
    SAFE_CLAUSES,
    SAFE_CONTRACT,
    SAFE_REGISTRY,
)

HERE = Path(__file__).resolve().parent
FONT = "korea"
LEFT, RIGHT = 50, 545


class _Page:
    def __init__(self, doc: pymupdf.Document) -> None:
        self.page = doc.new_page()
        self.y = 60.0

    def line(self, text: str, size: float = 10.5, *, indent: float = 0, gap: float = 8) -> None:
        rect = pymupdf.Rect(LEFT + indent, self.y, RIGHT, 800)
        spare = self.page.insert_textbox(rect, text, fontname=FONT, fontsize=size, lineheight=1.5)
        assert spare >= 0, "the fixture page is full"
        self.y += rect.height - spare + gap

    def rows(self, rows: list[tuple[str, str]], label_width: float = 110) -> None:
        for label, value in rows:
            top = self.y
            self.page.insert_textbox(pymupdf.Rect(LEFT + 6, top + 6, LEFT + label_width, top + 40), label, fontname=FONT, fontsize=10)
            rect = pymupdf.Rect(LEFT + label_width + 6, top + 6, RIGHT - 6, top + 120)
            spare = self.page.insert_textbox(rect, value, fontname=FONT, fontsize=10, lineheight=1.4)
            height = max(26.0, rect.height - spare + 12)
            self.page.draw_rect(pymupdf.Rect(LEFT, top, RIGHT, top + height), width=0.7)
            self.page.draw_line((LEFT + label_width, top), (LEFT + label_width, top + height), width=0.7)
            self.y = top + height
        self.y += 12


def _day(value: str) -> str:
    d = date.fromisoformat(value)
    return f"{d.year}년 {d.month}월 {d.day}일"


def _won(value: int) -> str:
    return f"금 {value:,}원정"


def contract_pdf(c: dict[str, Any], clauses: list[tuple[str, str]], *, two_pages: bool) -> bytes:
    with pymupdf.open() as doc:
        page = _Page(doc)
        page.line("주택임대차계약서 (견본: 가상의 문서)", 17, gap=4)
        page.line("[ ■ 전세   □ 보증금 있는 월세   □ 월세 ]", gap=10)
        page.line("[임차주택의 표시]", 12, gap=4)
        kind = {"villa": "다세대주택", "apartment": "아파트"}[c["building_type"]]
        page.rows([("소재지", c["address"]), ("건물", f"구조·용도: {c['structure']} / {kind}"), ("임차할 부분", f"전용면적 {c['area_m2']}㎡")])
        page.line("[계약내용]", 12, gap=4)
        page.rows([
            ("보증금", _won(c["deposit"])),
            ("계약금", f"{_won(c['down_payment'])}은 계약 시({_day(c['down_payment_date'])})에 지불하고 영수함."),
            ("잔금", f"{_won(c['balance'])}은 {_day(c['balance_date'])}에 지불한다."),
            ("임대차 기간", f"임대인은 {_day(c['start_date'])}에 주택을 인도하고, 기간은 {_day(c['end_date'])}까지로 한다."),
        ])
        if two_pages:
            page.line("- 1 -", gap=0)
            page = _Page(doc)
        page.line("[특약사항]", 12, gap=4)
        for number, (text, _) in enumerate(clauses, start=1):
            page.line(f"{number}. {text}", gap=4)
        page.y += 8
        page.line("본 계약을 증명하기 위하여 계약 당사자가 이의 없음을 확인하고 각각 서명·날인한다.", 9.5)
        landlord = c["landlord"].split(" (")[0]
        page.rows([
            ("임대인", f"성명 {landlord}    주민등록번호 809901-1234567    전화 010-1234-5678"),
            ("임차인", f"성명 {c['tenant']}    주민등록번호 909901-1234567    전화 010-8765-4321"),
            ("개업공인중개사", c["agent"]),
        ])
        return bytes(doc.tobytes())


def scans(pdf: bytes, dpi: int = 110) -> list[bytes]:
    """The pages as JPEG pictures (no text layer): what a phone camera or the browser sends."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return [bytes(page.get_pixmap(dpi=dpi).tobytes("jpeg", jpg_quality=85)) for page in doc]


def registry_pdf(r: dict[str, Any], *, two_pages: bool) -> bytes:
    with pymupdf.open() as doc:
        page = _Page(doc)
        page.line("등기사항전부증명서 (말소사항 포함) - 집합건물 (견본: 가상의 문서)", 13)
        page.line("【 표제부 】", 12, gap=4)
        page.rows([("소재지번", r["address"])])
        page.line("【 갑구 】 (소유권에 관한 사항)", 12, gap=4)
        page.rows([("1  소유권보존", "접수 2012년 3월 2일"),
                   ("2  소유권이전", f"접수 2020년 6월 15일   소유자 {r['owners'][0]}  809901-*******")])
        if two_pages:
            page.line("- 1 / 2 -", gap=0)
            page = _Page(doc)
        page.line("【 을구 】 (소유권 이외의 권리에 관한 사항)", 12, gap=4)
        if r["mortgages"]:
            page.rows([
                (f"{n}  근저당권설정", f"접수 {_day(m['date'])}   채권최고액 {_won(m['max_claim'])}   근저당권자 주식회사 가상은행")
                for n, m in enumerate(r["mortgages"], start=1)
            ])
        else:
            page.line("기록사항 없음")
        page.line(f"열람일시: {_day(r['issue_date'])} 10시 00분")
        return bytes(doc.tobytes())


def risky_contract_pages() -> list[bytes]:
    return scans(contract_pdf(RISKY_CONTRACT, RISKY_CLAUSES, two_pages=True))


def safe_contract_pages() -> list[bytes]:
    return scans(contract_pdf(SAFE_CONTRACT, SAFE_CLAUSES, two_pages=False))


def risky_registry_pdf() -> bytes:
    return registry_pdf(RISKY_REGISTRY, two_pages=True)


def safe_registry_pdf() -> bytes:
    return registry_pdf(SAFE_REGISTRY, two_pages=False)


def write_all(folder: Path = HERE) -> None:
    files = {f"전세계약서-위험-{n}-generated.jpg": p for n, p in enumerate(risky_contract_pages(), start=1)}
    files |= {"전세계약서-안전-generated.jpg": safe_contract_pages()[0], "등기부-위험-generated.pdf": risky_registry_pdf(),
              "등기부-안전-generated.pdf": safe_registry_pdf()}
    for name, data in files.items():
        (folder / name).write_bytes(data)
        print(f"wrote {name} ({len(data):,} bytes)")


if __name__ == "__main__":
    write_all()
