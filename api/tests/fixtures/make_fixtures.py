"""Generate Korean sample files for tests and manual uploads.

    uv run python tests/fixtures/make_fixtures.py

Writes 연차휴가-generated.{pdf,docx,xlsx,hwpx}, 취업규칙-generated.{docx,pdf} and
취업규칙-v2-generated.docx (the revised version used by compare_documents) and 회의-generated.wav (60 s tone)
next to this file (git-ignored). Tests call
the make_* functions directly and keep the bytes in memory.
The real HWP files (sample.hwp, sample-report.hwp) are NOT generated: see FIXTURES_NOTICE.md.
"""

import io
import math
import struct
import wave
import zipfile
from pathlib import Path

import pymupdf
from docx import Document
from openpyxl import Workbook

HERE = Path(__file__).resolve().parent

TABLE = [
    ["구분", "연차 일수", "비고"],
    ["1년 미만", "11일", "매월 1일 발생"],
    ["1년 이상", "15일", "80% 이상 출근 시"],
    ["3년 이상", "16일", "2년마다 1일 가산"],
]


def make_pdf() -> bytes:
    """2 pages: a big heading, paragraphs, a ruled table, and a footer on both pages.

    Uses PyMuPDF's built-in Korean font ("korea"), so no font file is needed.
    """
    doc = pymupdf.open()
    font = "korea"

    page = doc.new_page()
    page.insert_text((72, 80), "연차휴가 운영 지침", fontname=font, fontsize=20)
    page.insert_text((72, 120), "이 지침은 회사의 연차휴가 사용 기준을 설명합니다.", fontname=font, fontsize=11)
    page.insert_text((72, 140), "모든 직원은 근로기준법에 따라 유급휴가를 받습니다.", fontname=font, fontsize=11)
    page.insert_text((72, 180), "1. 연차 발생 기준", fontname=font, fontsize=15)
    # A ruled 4x3 table: lines + text, so the table finder can see the grid.
    x0, y0, col_w, row_h = 72, 200, 150, 24
    for r in range(len(TABLE) + 1):
        page.draw_line((x0, y0 + r * row_h), (x0 + 3 * col_w, y0 + r * row_h))
    for c in range(4):
        page.draw_line((x0 + c * col_w, y0), (x0 + c * col_w, y0 + len(TABLE) * row_h))
    for r, row in enumerate(TABLE):
        for c, cell in enumerate(row):
            page.insert_text((x0 + c * col_w + 6, y0 + r * row_h + 16), cell, fontname=font, fontsize=10)
    _footer(page, 1)

    page = doc.new_page()
    page.insert_text((72, 80), "2. 연차 사용 절차", fontname=font, fontsize=15)
    page.insert_text((72, 110), "연차는 사용 3일 전까지 팀장에게 신청해야 합니다.", fontname=font, fontsize=11)
    page.insert_text((72, 130), "미사용 연차는 다음 해로 이월되지 않습니다.", fontname=font, fontsize=11)
    _footer(page, 2)

    data = doc.tobytes()
    doc.close()
    return bytes(data)


def _footer(page: pymupdf.Page, number: int) -> None:
    page.insert_text((72, 800), "AI Workspace 샘플 문서", fontname="korea", fontsize=8)
    page.insert_text((290, 820), f"- {number} -", fontname="korea", fontsize=8)


def make_docx() -> bytes:
    doc = Document()
    doc.add_heading("연차휴가 운영 지침", level=1)
    doc.add_paragraph("이 지침은 회사의 연차휴가 사용 기준을 설명합니다.")
    doc.add_heading("연차 발생 기준", level=2)
    table = doc.add_table(rows=len(TABLE), cols=3)
    for r, row in enumerate(TABLE):
        for c, cell in enumerate(row):
            table.cell(r, c).text = cell
    doc.add_paragraph("표에 없는 경우는 인사팀에 문의하세요.")
    doc.add_heading("연차 사용 절차", level=2)
    doc.add_paragraph("사용 3일 전까지 신청합니다.", style="List Bullet")
    doc.add_paragraph("팀장 승인 후 사용합니다.", style="List Bullet")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def make_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "연차현황"
    ws.append(["이름", "부서", "잔여 연차"])
    ws.append(["김민지", "개발팀", 12])
    ws.append(["이준호", "인사팀", 7.0])
    ws.append([None, None, None])  # empty row: splits into a second table
    ws.append(["합계", None, 19])
    ws2 = wb.create_sheet("휴가규정")
    ws2.append(["항목", "내용"])
    ws2.append(["신청 기한", "3일 전"])
    ws2.append(["승인권자", "팀장"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


_HWPX_NS = (
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"'
)


def _hwpx_paragraph(text: str, style: str = "0") -> str:
    return f'<hp:p id="0" paraPrIDRef="0" styleIDRef="{style}"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p>'


def _hwpx_table(table: list[list[str]]) -> str:
    rows = "".join(
        "<hp:tr>"
        + "".join(
            f'<hp:tc><hp:subList>{_hwpx_paragraph(cell)}</hp:subList>'
            f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/></hp:tc>'
            for c, cell in enumerate(row)
        )
        + "</hp:tr>"
        for r, row in enumerate(table)
    )
    return (
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0"><hp:run charPrIDRef="0">'
        f'<hp:tbl rowCnt="{len(table)}" colCnt="{len(table[0])}">{rows}</hp:tbl>'
        "</hp:run></hp:p>"
    )


def make_hwpx() -> bytes:
    return hwpx_file("연차휴가 운영 지침", [
        _hwpx_paragraph("연차휴가 운영 지침", style="1"),
        _hwpx_paragraph("이 지침은 회사의 연차휴가 사용 기준을 설명합니다."),
        _hwpx_paragraph("모든 직원은 근로기준법에 따라 유급휴가를 받습니다."),
        _hwpx_table(TABLE),
        _hwpx_paragraph("□ 연차는 사용 3일 전까지 신청합니다."),
    ])


def hwpx_file(title: str, body: list[str]) -> bytes:
    """A minimal valid HWPX: mimetype (stored first), manifest, header (styles), one section."""
    section = f'<?xml version="1.0" encoding="UTF-8"?><hs:sec {_HWPX_NS}>' + "".join(body) + "</hs:sec>"
    header = (
        f'<?xml version="1.0" encoding="UTF-8"?><hh:head {_HWPX_NS} version="1.4" secCnt="1">'
        "<hh:refList><hh:styles itemCnt=\"2\">"
        '<hh:style id="0" type="PARA" name="바탕글" engName="Normal"/>'
        '<hh:style id="1" type="PARA" name="개요 1" engName="Outline 1"/>'
        "</hh:styles></hh:refList></hh:head>"
    )
    content_hpf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" version="" unique-identifier="" id="">'
        f"<opf:metadata><opf:title>{title}</opf:title><opf:language>ko</opf:language></opf:metadata>"
        "<opf:manifest>"
        '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
        '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>'
        "</opf:manifest>"
        '<opf:spine><opf:itemref idref="header" linear="no"/><opf:itemref idref="section0" linear="yes"/></opf:spine>'
        "</opf:package>"
    )
    version = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" '
        'tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="0" buildNumber="1" '
        'os="1" xmlVersion="1.4" application="AI Workspace" appVersion="1.0"/>'
    )
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<ocf:rootfiles><ocf:rootfile full-path="Contents/content.hpf" '
        'media-type="application/hwpml-package+xml"/></ocf:rootfiles></ocf:container>'
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        # Like EPUB/ODF: "mimetype" must be the FIRST entry and stored uncompressed.
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("version.xml", version, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", content_hpf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", header, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", section, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


# --- 취업규칙 (company rules): demo data with Korean legal structure -----------------
# Element kinds: title, chapter (장/부칙), article (a paragraph starting with 제N조),
# para (a following 항 ②③…), item (list item), table.

def _leave_note(years: int) -> str:
    if years < 3:
        return "기본 15일 (1년간 80% 이상 출근 시)"
    if 15 + (years - 1) // 2 >= 25:
        return "법정 한도 25일 적용 (가산휴가 포함)"
    return f"기본 15일 + 가산 {(years - 1) // 2}일 (2년마다 1일)"


LEAVE_TABLE = [["근속연수", "연차 일수", "비고"], ["1년 미만", "11일", "1개월 개근 시 1일씩 발생 (최대 11일)"]] + [
    [f"{years}년", f"{min(15 + (years - 1) // 2, 25)}일", _leave_note(years)] for years in range(1, 31)
]

RULES: list[tuple[str, object]] = [
    ("title", "취업규칙"),
    ("chapter", "제1장 총칙"),
    ("article", "제1조(목적) 이 규칙은 주식회사 에이아이워크스페이스(이하 \"회사\"라 한다)의 직원의 근로조건과 복무에 관한 사항을 정함을 목적으로 한다."),
    ("article", "제2조(적용범위) 이 규칙은 회사에 근무하는 모든 직원에게 적용한다. 다만, 단시간 근로자에 대하여는 별도로 정할 수 있다."),
    ("article", "제3조(정의) 이 규칙에서 \"직원\"이란 회사와 근로계약을 체결한 사람을 말한다. \"부서장\"이란 각 부서를 책임지는 관리자를 말한다."),
    ("chapter", "제2장 근무"),
    ("article", "제4조(근무시간) ① 근무시간은 휴게시간을 제외하고 1일 8시간, 1주 40시간으로 한다."),
    ("para", "② 시업시각은 오전 9시, 종업시각은 오후 6시로 한다. 다만, 업무상 필요한 경우 부서장의 승인을 받아 조정할 수 있다."),
    ("article", "제5조(휴게) 휴게시간은 낮 12시부터 오후 1시까지 1시간으로 한다. 직원은 휴게시간을 자유롭게 이용할 수 있다."),
    ("article", "제6조(연장근무) ① 연장근무는 1주 12시간을 초과할 수 없다. ② 연장근무를 하려는 직원은 사전에 부서장의 승인을 받아야 한다. ③ 연장근무에 대하여는 통상임금의 50퍼센트 이상을 가산하여 지급한다."),
    ("article", "제7조(복무의무) 직원은 다음 각 호의 사항을 지켜야 한다."),
    ("item", "1. 회사의 규칙과 부서장의 정당한 업무 지시를 따른다."),
    ("item", "2. 직무상 알게 된 회사의 비밀을 재직 중은 물론 퇴직 후에도 누설하지 않는다."),
    ("item", "3. 회사의 명예를 훼손하거나 품위를 손상하는 행위를 하지 않는다."),
    ("item", "4. 회사의 자산을 업무 외의 목적으로 사용하지 않는다."),
    ("item", "5. 다른 직원에게 직장 내 괴롭힘이나 성희롱을 하지 않는다."),
    ("article", "제8조(출장) 업무상 출장이 필요한 직원은 출장 3일 전까지 출장신청서를 제출하여 부서장의 승인을 받아야 한다. 출장 후 5일 이내에 출장보고서를 제출한다."),
    ("chapter", "제3장 휴가 및 경비"),
    ("article", "제9조(휴일) 회사의 휴일은 주휴일(일요일), 근로자의 날, 관공서의 공휴일에 관한 규정에 따른 공휴일 및 대체공휴일로 한다."),
    ("article", "제10조(연차휴가) ① 회사는 1년간 80퍼센트 이상 출근한 직원에게 15일의 유급휴가를 준다. ② 3년 이상 계속 근로한 직원에게는 최초 1년을 초과하는 계속 근로 연수 매 2년에 대하여 1일을 가산한 유급휴가를 준다. 이 경우 가산휴가를 포함한 총 휴가 일수는 25일을 한도로 한다."),
    ("para", "③ 근속연수별 연차 일수는 다음 표와 같다."),
    ("table", LEAVE_TABLE),
    ("article", "제11조(병가) 직원이 업무 외의 질병이나 부상으로 근무할 수 없는 경우 연간 60일의 범위에서 병가를 받을 수 있다. 7일 이상의 병가는 의사의 진단서를 제출하여야 한다."),
    ("article", "제12조(경조사휴가) 직원 본인의 결혼은 5일, 자녀의 결혼은 1일, 배우자의 출산은 10일, 부모 및 배우자의 사망은 5일의 경조사휴가를 준다."),
    ("article", "제13조(경비 처리) ① 직원이 업무를 수행하면서 지출한 비용은 이 조에서 정하는 바에 따라 회사가 부담한다. 업무와 관련 없는 개인적인 비용은 회사가 부담하지 않는다."),
    ("para", "② 경비는 교통비, 숙박비, 식비, 회의비, 도서구입비, 교육훈련비로 구분한다. 각 경비의 한도는 직급과 출장 지역에 따라 별도의 경비 지급 기준표에서 정한다. 교통비는 대중교통 이용을 원칙으로 하며, 업무상 부득이한 경우에 한하여 택시나 자가용 이용을 인정한다."),
    ("para", "③ 숙박비는 1박당 국내 10만 원, 해외 미화 200달러를 한도로 실비를 지급한다. 다만, 물가가 높은 지역으로 출장하는 경우에는 부서장의 사전 승인을 받아 한도를 초과하여 지급할 수 있다. 식비는 1식당 1만 2천 원을 한도로 한다."),
    ("para", "④ 회의비는 외부 고객이나 협력사와의 업무 협의를 위하여 지출하는 비용을 말한다. 회의비를 지출한 직원은 참석자 명단과 협의 내용을 기록하여 증빙과 함께 제출하여야 한다. 1회 30만 원을 초과하는 회의비는 사전에 부서장의 승인을 받아야 한다."),
    ("para", "⑤ 도서구입비와 교육훈련비는 직무와 직접 관련된 경우에만 지급한다. 교육훈련을 마친 직원은 교육 종료 후 2주 이내에 교육결과보고서를 제출하여야 하며, 회사는 필요한 경우 그 내용을 다른 직원과 공유하게 할 수 있다."),
    ("para", "⑥ 경비를 허위로 청구하거나 과다하게 청구한 사실이 확인된 경우 회사는 지급한 금액을 환수하고, 그 정도에 따라 징계할 수 있다. 반복하여 허위로 청구한 직원에 대하여는 법인카드 사용을 제한할 수 있다."),
    ("article", "제14조(법인카드) 법인카드는 업무 목적으로만 사용하여야 하며, 사용 후 3일 이내에 영수증을 경비 시스템에 등록한다. 법인카드를 분실한 경우 즉시 재무팀에 신고하여야 한다."),
    ("article", "제15조(경비 정산) 경비는 매월 말일까지 정산하며, 회사는 다음 달 10일에 급여와 함께 지급한다. 증빙이 없는 경비는 지급하지 않는다."),
    ("chapter", "부칙"),
    ("article", "제1조(시행일) 이 규칙은 2025년 1월 1일부터 시행한다."),
]


# --- 취업규칙 v2: a revised version, for compare_documents (Step 10) -------------------------
# Exactly 4 changes against v1:
#   1. 제5조(휴게)   wording: "자유롭게 이용할 수 있다" -> "자유롭게 사용할 수 있다"
#   2. 제10조(연차휴가) 15일 -> 16일
#   3. 제14조(법인카드) removed
#   4. 제16조(재택근무) added
V2_CHANGES = {
    "제5조(휴게)": ("자유롭게 이용할 수 있다", "자유롭게 사용할 수 있다"),
    "제10조(연차휴가)": ("15일의 유급휴가를 준다", "16일의 유급휴가를 준다"),
}
V2_REMOVED = "제14조(법인카드)"
V2_ADDED = (
    "제16조(재택근무) ① 직원은 부서장의 승인을 받아 주 2일 이내에서 재택근무를 할 수 있다. "
    "② 재택근무를 하는 직원은 근무시간 중 메신저와 전화로 연락이 가능하여야 한다. "
    "③ 회사는 재택근무에 필요한 노트북 등 장비를 지원한다."
)


def rules_v2() -> list[tuple[str, object]]:
    rules: list[tuple[str, object]] = []
    for kind, value in RULES:
        if kind == "article" and str(value).startswith(V2_REMOVED):
            continue
        if kind == "article":
            for label, (old, new) in V2_CHANGES.items():
                if str(value).startswith(label):
                    assert old in str(value), label
                    value = str(value).replace(old, new)
        if kind == "chapter" and value == "부칙":
            rules.append(("article", V2_ADDED))
        rules.append((kind, value))
    return rules


def make_rules_docx(rules: list[tuple[str, object]] | None = None) -> bytes:
    """취업규칙 as Word: Title + Heading 1 chapters; articles are PLAIN paragraphs (like real files)."""
    doc = Document()
    for kind, value in rules or RULES:
        if kind == "title":
            doc.add_heading(str(value), level=0)
        elif kind == "chapter":
            doc.add_heading(str(value), level=1)
        elif kind == "item":
            doc.add_paragraph(str(value), style="List Number")
        elif kind == "table":
            rows = value  # type: ignore[assignment]
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))  # type: ignore[arg-type]
            table.style = "Table Grid"
            for r, row in enumerate(rows):  # type: ignore[arg-type]
                for c, cell in enumerate(row):
                    table.cell(r, c).text = cell
        else:  # article, para
            doc.add_paragraph(str(value))
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


class _PdfWriter:
    """Tiny flowing layout on top of PyMuPDF: wraps text, breaks pages, draws ruled tables."""

    LEFT, RIGHT, TOP, BOTTOM = 60, 535, 60, 780

    def __init__(self) -> None:
        self.doc = pymupdf.open()
        self.page = self.doc.new_page()
        self.y = self.TOP

    def new_page(self) -> None:
        self.page = self.doc.new_page()
        self.y = self.TOP

    def text(self, value: str, size: float, *, indent: float = 0, gap: float = 6) -> None:
        for attempt in range(2):
            rect = pymupdf.Rect(self.LEFT + indent, self.y, self.RIGHT, self.BOTTOM)
            spare = self.page.insert_textbox(rect, value, fontname="korea", fontsize=size, lineheight=1.5)
            if spare >= 0:
                self.y = self.BOTTOM - spare + gap
                return
            if attempt == 0:
                self.new_page()
        raise ValueError("paragraph does not fit on one page")

    def table(self, rows: list[list[str]], widths: list[float], row_h: float = 18) -> None:
        header = rows[0]
        self._row(header)
        for row in rows[1:]:
            if self.y + row_h > self.BOTTOM:
                self.new_page()
                self._row(header)  # repeat the header on the next page, like real documents
            self._row(row, widths, row_h)
        self.y += 8

    def _row(self, row: list[str], widths: list[float] | None = None, row_h: float = 18) -> None:
        widths = widths or [110, 90, 275]
        x = self.LEFT
        self.page.draw_line((x, self.y), (x + sum(widths), self.y))
        self.page.draw_line((x, self.y + row_h), (x + sum(widths), self.y + row_h))
        for width, cell in zip(widths, row, strict=True):
            self.page.draw_line((x, self.y), (x, self.y + row_h))
            self.page.insert_text((x + 5, self.y + 13), cell, fontname="korea", fontsize=9)
            x += width
        self.page.draw_line((x, self.y), (x, self.y + row_h))
        self.y += row_h

    def tobytes(self) -> bytes:
        data = bytes(self.doc.tobytes())
        self.doc.close()
        return data


def make_rules_v2_docx() -> bytes:
    return make_rules_docx(rules_v2())


def make_rules_pdf() -> bytes:
    pdf = _PdfWriter()
    for kind, value in RULES:
        if kind == "title":
            pdf.text(str(value), 22, gap=14)
        elif kind == "chapter":
            pdf.text(str(value), 15, gap=8)
        elif kind == "item":
            pdf.text(str(value), 10.5, indent=14, gap=3)
        elif kind == "table":
            pdf.table(value, [110, 90, 275])  # type: ignore[arg-type]
        else:
            pdf.text(str(value), 10.5)
    return pdf.tobytes()


MAKERS = {"pdf": make_pdf, "docx": make_docx, "xlsx": make_xlsx, "hwpx": make_hwpx}
RULES_MAKERS = {"docx": make_rules_docx, "pdf": make_rules_pdf}
RULES_V2_MAKERS = {"docx": make_rules_v2_docx}


def make_wav(seconds: float, rate: int = 8000) -> bytes:
    """A quiet 220 Hz tone (not silence, so a real decoder finds sound too)."""
    period = [int(2000 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(rate)]
    second = struct.pack(f"<{rate}h", *period)
    data = (second * (int(seconds) + 1))[: int(seconds * rate) * 2]
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(data)
    return out.getvalue()


def main() -> None:
    outputs = [(f"연차휴가-generated.{ext}", make) for ext, make in MAKERS.items()]
    outputs += [(f"취업규칙-generated.{ext}", make) for ext, make in RULES_MAKERS.items()]
    outputs += [(f"취업규칙-v2-generated.{ext}", make) for ext, make in RULES_V2_MAKERS.items()]
    outputs.append(("회의-generated.wav", lambda: make_wav(60)))  # LLM_MODE=fake "hears" its fixed meeting in it
    for name, make in outputs:
        path = HERE / name
        path.write_bytes(make())
        print(f"wrote {path.relative_to(HERE.parent.parent)} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
