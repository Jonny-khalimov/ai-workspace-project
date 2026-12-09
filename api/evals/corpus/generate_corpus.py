"""Generate the evaluation demo corpus: the fictional company (주)한빛테크.

    uv run python -m evals.corpus.generate_corpus

Writes 8 files to evals/corpus/files/ and evals/corpus/manifest.json (title, file, type, what each
document is for). Everything is FICTIONAL (no real people or companies), except sample.hwp: a public
Korean government press release (see tests/fixtures/FIXTURES_NOTICE.md), kept as an UNRELATED
document, so we can test that search is not distracted by it.

Formats are mixed on purpose (PDF, DOCX, XLSX, HWPX, HWP), because every parser must work.
Facts that the test set relies on:
  - in TWO documents (multi-document questions), e.g. 숙박비: 취업규칙 제13조 + 경비 처리 규정 제4조;
    결혼: 취업규칙 제12조 (휴가 5일) + 복리후생 안내 '경조금' (100만 원);
    재택근무: 취업규칙(2026 개정) 제16조 + 재택근무 운영 지침;
    보안교육: 정보보안 정책 제15조 + 온보딩 가이드 '3. 첫 주에 할 일'.
  - CONFLICTING between 취업규칙 (2025) and 취업규칙 (2026 개정): 연차 15일 -> 16일 (text and leave table),
    배우자 출산휴가 10일 -> 20일, 시행일 2025-01-01 -> 2026-03-01, 제14조(법인카드) removed,
    제16조(재택근무) added.
Reused in Step 15 as the demo workspace. Re-running overwrites the files (deterministic output,
except PDF/DOCX/XLSX internal timestamps).
"""

import io
import json
import zipfile
from pathlib import Path

from docx import Document
from openpyxl import Workbook

from tests.fixtures.make_fixtures import _HWPX_NS, LEAVE_TABLE, RULES, V2_ADDED, _hwpx_paragraph, _PdfWriter

HERE = Path(__file__).resolve().parent
FILES = HERE / "files"
FIXTURES = HERE.parent.parent / "tests" / "fixtures"

COMPANY_OLD = "주식회사 에이아이워크스페이스"
COMPANY = "주식회사 한빛테크"

type Element = tuple[str, object]  # (kind, value): title, chapter, heading, heading2, article, para, item, table

# --------------------------------------------------------------------------------------
# 1 + 2. 취업규칙 (2025) and 취업규칙 (2026 개정): the existing fixtures, renamed company
# --------------------------------------------------------------------------------------


def rules_2025() -> list[Element]:
    return [(kind, str(value).replace(COMPANY_OLD, COMPANY) if isinstance(value, str) else value)
            for kind, value in RULES]


V2_EDITS = {
    # article label prefix: (old text, new text)
    "제5조(휴게)": ("자유롭게 이용할 수 있다", "자유롭게 사용할 수 있다"),
    "제10조(연차휴가)": ("15일의 유급휴가를 준다", "16일의 유급휴가를 준다"),
    "제12조(경조사휴가)": ("배우자의 출산은 10일", "배우자의 출산은 20일"),
    "제1조(시행일)": ("2025년 1월 1일", "2026년 3월 1일"),
}
V2_REMOVED = "제14조(법인카드)"


def _leave_note_2026(years: int) -> str:
    if years < 3:
        return "기본 16일 (1년간 80% 이상 출근 시)"
    if 16 + (years - 1) // 2 >= 25:
        return "한도 25일 적용 (가산휴가 포함)"
    return f"기본 16일 + 가산 {(years - 1) // 2}일 (2년마다 1일)"


# The 2026 table follows the new 16-day base (the 2025 table has 15), so text and table agree.
LEAVE_TABLE_2026 = [LEAVE_TABLE[0], LEAVE_TABLE[1]] + [
    [f"{years}년", f"{min(16 + (years - 1) // 2, 25)}일", _leave_note_2026(years)] for years in range(1, 31)
]
V2_TRANSITION = "제2조(경과조치) 이 규칙 시행 전에 발생한 연차휴가는 종전의 규정에 따른다."


def rules_2026() -> list[Element]:
    """Same changes as the v2 fixture (Step 10) plus two realistic ones (출산휴가, 시행일)."""
    out: list[Element] = []
    for kind, value in rules_2025():
        if kind == "title":
            value = "취업규칙 (2026년 개정)"
        if kind == "article" and str(value).startswith(V2_REMOVED):
            continue
        if kind == "table" and value == LEAVE_TABLE:
            value = LEAVE_TABLE_2026
        if kind == "article":
            for label, (old, new) in V2_EDITS.items():
                if str(value).startswith(label):
                    assert old in str(value), label
                    value = str(value).replace(old, new)
        if kind == "chapter" and value == "부칙":
            out.append(("article", V2_ADDED))
        out.append((kind, value))
    out.append(("article", V2_TRANSITION))
    return out


# --------------------------------------------------------------------------------------
# 3. 경비 처리 규정 (HWPX, with an amount table)
# --------------------------------------------------------------------------------------

EXPENSE_TABLE = [
    ["구분", "사원·대리", "과장·차장", "부장 이상"],
    ["국내 숙박비(1박)", "100,000원", "120,000원", "150,000원"],
    ["해외 숙박비(1박)", "US$200", "US$250", "US$300"],
    ["국내 일비(1일)", "30,000원", "40,000원", "50,000원"],
    ["해외 일비(1일)", "US$50", "US$60", "US$80"],
    ["식비(1식)", "12,000원", "12,000원", "15,000원"],
]

EXPENSE: list[Element] = [
    ("title", "경비 처리 규정"),
    ("chapter", "제1장 총칙"),
    ("article", "제1조(목적) 이 규정은 주식회사 한빛테크 취업규칙 제13조 및 제15조에 따라 경비의 지출, 증빙 및 "
                "정산에 필요한 세부 사항을 정함을 목적으로 한다."),
    ("article", "제2조(적용범위) 이 규정은 회사의 모든 임직원에게 적용한다. 회사가 비용을 부담하기로 한 파견 "
                "인력과 인턴에게도 이 규정을 준용한다."),
    ("article", "제3조(용어의 정의) 이 규정에서 \"적격증빙\"이란 세금계산서, 신용카드 매출전표, 현금영수증을 말한다. "
                "\"경비 시스템\"이란 회사의 전사 자원관리 시스템인 한빛 ERP의 경비 메뉴를 말한다."),
    ("chapter", "제2장 경비 기준"),
    ("article", "제4조(출장비 지급 기준) ① 출장비는 직급별로 다음 표의 금액을 한도로 실비를 지급한다."),
    ("table", EXPENSE_TABLE),
    ("para", "② 일비는 출장지에서의 교통비와 통신비를 보전하기 위한 정액 지급액이며, 당일 출장은 일비의 50퍼센트를 "
             "지급한다. ③ 한도를 초과하는 숙박비는 부서장의 사전 승인을 받은 경우에만 지급한다."),
    ("article", "제5조(교통비) ① 출장과 업무 이동은 대중교통 이용을 원칙으로 한다. ② 택시는 오후 10시 이후 퇴근, "
                "무거운 업무 물품 운반, 대중교통이 없는 지역 방문의 경우에 한하여 1회 50,000원까지 인정한다. "
                "③ 자가용을 이용한 경우 주행거리 1킬로미터당 250원의 유류비와 통행료 실비를 지급한다."),
    ("article", "제6조(회의비 및 접대비) ① 회의비는 참석자 1인당 50,000원을 한도로 한다. ② 1회 30만 원을 초과하는 "
                "회의비는 사전에 부서장의 승인을 받아야 한다. ③ 접대비는 1회 50만 원을 초과하는 경우 대표이사의 "
                "사전 승인을 받아야 한다."),
    ("article", "제7조(교육훈련비) ① 직무와 관련된 외부 교육, 세미나, 자격증 응시료는 1인당 연간 100만 원까지 "
                "지원한다. ② 외국어 학원비는 수강료의 50퍼센트를 지원하되, 출석률이 80퍼센트 미만이면 지원하지 않는다."),
    ("chapter", "제3장 증빙 및 정산"),
    ("article", "제8조(정산 기한) ① 경비는 지출일이 속한 달의 말일까지 경비 시스템에 등록하여야 한다. ② 기한이 지난 "
                "경비는 다음 달 말일까지 지연 사유서를 첨부하여 등록할 수 있다. ③ 지출일로부터 3개월이 지난 경비는 "
                "지급하지 않는다."),
    ("article", "제9조(증빙) ① 3만 원을 초과하는 지출은 적격증빙을 첨부하여야 한다. ② 3만 원 이하의 지출은 간이영수증으로 "
                "갈음할 수 있다. ③ 해외 지출은 현지 영수증과 카드 승인 내역을 함께 제출한다."),
    ("article", "제10조(지급) 승인된 경비는 매월 10일에 직원의 급여 계좌로 지급한다. 지급일이 휴일이면 그 전날 지급한다."),
    ("article", "제11조(법인카드 사용 제한) ① 법인카드는 유흥업소, 상품권 구매, 개인적인 용도로 사용할 수 없다. "
                "② 제1항을 위반한 사용액은 전액 환수하며, 재무팀은 위반 사실을 인사팀에 통보한다."),
    ("chapter", "부칙"),
    ("article", "제1조(시행일) 이 규정은 2025년 3월 1일부터 시행한다."),
]

# --------------------------------------------------------------------------------------
# 4. 정보보안 정책 (PDF)
# --------------------------------------------------------------------------------------

SECURITY: list[Element] = [
    ("title", "정보보안 정책"),
    ("chapter", "제1장 총칙"),
    ("article", "제1조(목적) 이 정책은 주식회사 한빛테크의 정보자산을 보호하고 보안사고를 예방하기 위하여 임직원이 "
                "지켜야 할 기준을 정함을 목적으로 한다."),
    ("article", "제2조(적용범위) 이 정책은 회사의 임직원과 회사 시스템에 접속하는 협력업체 직원에게 적용한다."),
    ("article", "제3조(책임) 정보보호최고책임자(CISO)는 정보보안팀을 총괄하며, 각 부서장은 소속 직원이 이 정책을 "
                "지키도록 관리할 책임이 있다."),
    ("chapter", "제2장 계정 및 접근 관리"),
    ("article", "제4조(계정 발급과 회수) ① 업무용 계정은 입사일에 IT지원팀이 발급한다. ② 퇴사자의 계정은 퇴사일 "
                "당일에 회수하며, 휴직자의 계정은 휴직 기간 동안 잠근다."),
    ("article", "제5조(비밀번호) ① 비밀번호는 12자 이상으로 하고 영문 대문자, 영문 소문자, 숫자, 특수문자 중 3종류 "
                "이상을 섞어야 한다. ② 비밀번호는 90일마다 변경하며, 최근 5개의 비밀번호는 다시 사용할 수 없다. "
                "③ 로그인에 5회 연속 실패하면 계정이 30분 동안 잠긴다."),
    ("article", "제6조(다중인증) 사외에서 사내 시스템에 접속하는 경우 OTP 앱을 이용한 다중인증을 반드시 거쳐야 한다."),
    ("chapter", "제3장 단말기 및 네트워크"),
    ("article", "제7조(업무용 PC) ① 업무에는 회사가 지급한 노트북만 사용한다. ② 화면보호기는 10분 동안 입력이 없으면 "
                "자동으로 잠기도록 설정하며, 디스크 암호화를 해제해서는 안 된다."),
    ("article", "제8조(원격 접속) 사외에서 사내망에 접속할 때에는 회사가 제공하는 VPN만 사용한다. 카페, 공항 등 공용 "
                "와이파이에서는 VPN을 연결하기 전에 업무 시스템에 접속해서는 안 된다."),
    ("article", "제9조(이동식 저장매체) USB 메모리 등 이동식 저장매체의 사용은 원칙적으로 금지한다. 업무상 꼭 필요한 "
                "경우 정보보안팀의 승인을 받은 암호화 USB만 사용할 수 있다."),
    ("chapter", "제4장 정보의 분류와 처리"),
    ("article", "제10조(정보 등급) 회사의 정보는 대외비, 사내한정, 공개의 3등급으로 분류한다. 등급이 표시되지 않은 "
                "문서는 사내한정으로 본다."),
    ("article", "제11조(외부 반출) 대외비 정보는 정보보안팀의 승인을 받은 후 암호화하여 반출한다. 반출 기록은 3년간 보관한다."),
    ("article", "제12조(개인정보) 고객의 개인정보는 업무에 필요한 최소한의 범위에서만 조회하며, 파일로 내려받을 때에는 "
                "주민등록번호와 연락처를 마스킹하여야 한다."),
    ("article", "제13조(생성형 AI 사용) ① 대외비 정보와 개인정보는 외부 생성형 AI 서비스에 입력해서는 안 된다. "
                "② 업무에는 정보보안팀이 승인한 AI 도구만 사용할 수 있다."),
    ("chapter", "제5장 사고 대응 및 교육"),
    ("article", "제14조(보안사고 신고) 보안사고나 그 징후를 알게 된 직원은 1시간 이내에 정보보안팀(내선 2300)에 "
                "신고하여야 한다."),
    ("article", "제15조(보안 교육) ① 신규 입사자는 입사 후 1주일 이내에 기본 보안교육을 이수하여야 한다. ② 모든 "
                "임직원은 연 1회, 4시간 이상의 정기 보안교육을 받아야 한다."),
    ("article", "제16조(위반 시 조치) 이 정책을 위반한 직원은 취업규칙에 따라 징계할 수 있으며, 위반 정도가 중대한 경우 "
                "시스템 접근 권한을 즉시 정지할 수 있다."),
    ("chapter", "부칙"),
    ("article", "제1조(시행일) 이 정책은 2025년 1월 1일부터 시행한다."),
]

# --------------------------------------------------------------------------------------
# 5. 복리후생 안내 (XLSX: one sheet per benefit table)
# --------------------------------------------------------------------------------------

BENEFIT_SHEETS: dict[str, list[list[str]]] = {
    "복지포인트": [
        ["근속기간", "연간 복지포인트", "비고"],
        ["1년 미만", "600,000포인트", "입사월 기준으로 남은 개월 수만큼 나누어 지급"],
        ["1년 이상 3년 미만", "1,200,000포인트", "매년 1월 1일 지급"],
        ["3년 이상 5년 미만", "1,500,000포인트", "매년 1월 1일 지급"],
        ["5년 이상", "1,800,000포인트", "매년 1월 1일 지급"],
        ["공통", "1포인트 = 1원", "그해 12월 31일까지 사용, 다음 해로 이월 불가"],
    ],
    "경조금": [
        ["구분", "경조금", "비고"],
        ["본인 결혼", "1,000,000원", "화환 지급"],
        ["자녀 결혼", "300,000원", "-"],
        ["배우자 출산", "500,000원", "-"],
        ["부모·배우자 사망", "1,000,000원", "조화 지급, 상조 물품 지원"],
        ["조부모 사망", "300,000원", "조화 지급"],
        ["신청 방법", "한빛 ERP 경조금 메뉴", "경조사 발생일로부터 30일 이내 신청"],
    ],
    "건강검진": [
        ["대상", "주기", "지원 금액", "비고"],
        ["전 직원", "연 1회", "1인당 500,000원 한도", "지정 검진기관 이용"],
        ["직원 배우자", "2년 1회", "1인당 300,000원 한도", "-"],
        ["만 40세 이상 직원", "연 1회", "위·대장 내시경 추가 지원", "수면 내시경 비용 포함"],
    ],
    "기타 지원": [
        ["항목", "내용", "금액"],
        ["자기계발비", "도서, 온라인 강의 구입비", "월 100,000원"],
        ["통신비", "개인 휴대전화 요금 보조", "월 50,000원"],
        ["식대", "식대 카드로 지급", "월 200,000원"],
        ["동호회 지원", "사내 동호회 활동비", "1인당 월 20,000원"],
        ["장기근속 포상 (5년)", "포상 휴가 5일 + 포상금", "1,000,000원"],
        ["장기근속 포상 (10년)", "포상 휴가 10일 + 포상금", "3,000,000원"],
    ],
}

# --------------------------------------------------------------------------------------
# 6. 신입사원 온보딩 가이드 (DOCX: headings + lists, no 제N조)
# --------------------------------------------------------------------------------------

ONBOARDING: list[Element] = [
    ("title", "신입사원 온보딩 가이드"),
    ("heading", "1. 환영합니다"),
    ("para", "주식회사 한빛테크에 오신 것을 환영합니다. 한빛테크는 2015년에 설립된 기업용 협업 소프트웨어 회사로, "
             "본사는 경기도 성남시에 있으며 임직원은 약 180명입니다. 이 가이드는 입사 첫날부터 수습 기간이 끝날 "
             "때까지 알아야 할 내용을 정리한 것입니다."),
    ("heading", "2. 입사 첫날 일정"),
    ("item", "09:00 본사 3층 인사팀 방문, 출입카드 수령"),
    ("item", "09:30 IT지원팀에서 노트북과 업무용 계정 수령"),
    ("item", "10:00 회사 소개 오리엔테이션 (2시간)"),
    ("item", "12:00 팀 환영 점심 (버디와 함께)"),
    ("item", "14:00 온라인 기본 보안교육 수강 (1시간)"),
    ("item", "16:00 팀장과 1:1 면담"),
    ("heading", "3. 첫 주에 할 일"),
    ("item", "근로계약서와 개인정보 수집·이용 동의서를 입사 첫날까지 인사팀에 제출합니다."),
    ("item", "급여 계좌는 입사 후 3일 이내에 한빛 ERP에 등록합니다."),
    ("item", "기본 보안교육은 입사 후 1주일 이내에 반드시 이수합니다."),
    ("item", "사내 메신저 프로필에 사진과 담당 업무를 등록합니다."),
    ("item", "버디와 매주 한 번 30분 동안 커피챗을 합니다."),
    ("heading", "4. 수습 기간"),
    ("para", "수습 기간은 입사일로부터 3개월이며, 수습 기간에도 급여는 100퍼센트 지급됩니다. 수습 종료 2주 전에 "
             "팀장과 평가 면담을 하고, 평가 결과는 인사팀이 서면으로 알려 드립니다. 수습 기간 중에는 재택근무를 "
             "할 수 없습니다."),
    ("heading", "5. 근무와 휴가 기본 안내"),
    ("para", "근무시간은 오전 9시부터 오후 6시까지이고 점심시간은 낮 12시부터 1시간입니다. 입사 첫해에는 1개월 "
             "개근할 때마다 연차가 1일씩 생깁니다. 연차는 한빛 ERP에서 신청하며, 사용 3일 전까지 팀장의 승인을 "
             "받아야 합니다."),
    ("heading", "6. 자주 묻는 질문"),
    ("item", "Q. 주차를 할 수 있나요? A. 본사 주차장은 방문 고객과 장애인 차량 전용이며, 직원은 대중교통 이용을 "
             "권장합니다."),
    ("item", "Q. 복지포인트는 언제 들어오나요? A. 입사한 다음 달 1일에 남은 개월 수만큼 나누어 지급됩니다."),
    ("item", "Q. 노트북은 어떤 기종인가요? A. MacBook Pro와 Windows 노트북 중에서 고를 수 있습니다."),
    ("item", "Q. 명함은 언제 받나요? A. 입사 후 1주일 안에 인사팀이 신청해 드리며, 보통 5영업일 뒤에 받습니다."),
    ("heading", "7. 주요 연락처"),
    ("item", "인사팀: 내선 2100"),
    ("item", "IT지원팀: 내선 2200"),
    ("item", "정보보안팀: 내선 2300"),
    ("item", "재무팀: 내선 2400"),
]

# --------------------------------------------------------------------------------------
# 7. 재택근무 운영 지침 (HWPX)
# --------------------------------------------------------------------------------------

REMOTE: list[Element] = [
    ("title", "재택근무 운영 지침"),
    ("article", "제1조(목적) 이 지침은 취업규칙 제16조에 따른 재택근무의 대상, 절차와 근무 기준을 정함을 목적으로 한다."),
    ("article", "제2조(대상) 재택근무는 수습 기간이 끝난 직원이 신청할 수 있다. 수습 기간 중인 직원과 고객사에 "
                "상주하는 직원은 재택근무를 할 수 없다."),
    ("article", "제3조(신청 및 승인) ① 재택근무를 하려는 직원은 전주 금요일까지 한빛 ERP로 신청하고 부서장의 승인을 "
                "받아야 한다. ② 재택근무는 주 2일 이내로 하며, 팀 전체 회의가 있는 월요일에는 재택근무를 할 수 없다."),
    ("article", "제4조(근무시간) ① 재택근무일의 근무시간은 사무실 근무와 같다. ② 오전 10시부터 오후 4시까지는 "
                "코어타임으로, 메신저에 접속한 상태를 유지하고 30분 안에 응답하여야 한다."),
    ("article", "제5조(보안) ① 재택근무 중에는 정보보안 정책 제8조에 따라 반드시 회사 VPN에 접속하여 일한다. "
                "② 카페 등 공공장소에서의 재택근무와 가족과 함께 쓰는 PC의 사용은 금지한다."),
    ("article", "제6조(장비 및 비용) ① 회사는 노트북을 지원하며, 신청한 직원에게 모니터 1대를 대여한다. "
                "② 재택근무를 한 달에는 인터넷과 전기 요금을 보조하기 위하여 재택근무 수당 월 30,000원을 지급한다."),
    ("article", "제7조(업무 보고) 재택근무를 한 직원은 매주 금요일 오후 5시까지 주간 업무 보고서를 제출한다."),
    ("article", "제8조(재택근무의 중단) 업무 성과가 크게 떨어지거나 보안 규정을 위반한 경우 부서장은 해당 직원의 "
                "재택근무를 중단시킬 수 있다."),
    ("chapter", "부칙"),
    ("article", "제1조(시행일) 이 지침은 2026년 3월 1일부터 시행한다."),
]

# --------------------------------------------------------------------------------------
# Writers
# --------------------------------------------------------------------------------------


def write_docx(elements: list[Element]) -> bytes:
    doc = Document()
    for kind, value in elements:
        if kind == "title":
            doc.add_heading(str(value), level=0)
        elif kind in ("chapter", "heading"):
            doc.add_heading(str(value), level=1)
        elif kind == "heading2":
            doc.add_heading(str(value), level=2)
        elif kind == "item":
            doc.add_paragraph(str(value), style="List Bullet")
        elif kind == "table":
            rows: list[list[str]] = value  # type: ignore[assignment]
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    table.cell(r, c).text = cell
        else:  # article, para
            doc.add_paragraph(str(value))
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def write_pdf(elements: list[Element]) -> bytes:
    pdf = _PdfWriter()
    for kind, value in elements:
        if kind == "title":
            pdf.text(str(value), 22, gap=14)
        elif kind in ("chapter", "heading"):
            pdf.text(str(value), 15, gap=8)
        elif kind == "item":
            pdf.text(str(value), 10.5, indent=14, gap=3)
        elif kind == "table":
            rows: list[list[str]] = value  # type: ignore[assignment]
            pdf.table(rows, [110, 90, 275] if len(rows[0]) == 3 else [475 / len(rows[0])] * len(rows[0]))
        else:
            pdf.text(str(value), 10.5)
    return pdf.tobytes()


def write_xlsx(sheets: dict[str, list[list[str]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


def _hwpx_table(rows: list[list[str]]) -> str:
    cells = "".join(
        "<hp:tr>"
        + "".join(
            f'<hp:tc><hp:subList>{_hwpx_paragraph(cell)}</hp:subList><hp:cellAddr colAddr="{c}" rowAddr="{r}"/></hp:tc>'
            for c, cell in enumerate(row)
        )
        + "</hp:tr>"
        for r, row in enumerate(rows)
    )
    return (
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0"><hp:run charPrIDRef="0">'
        f'<hp:tbl rowCnt="{len(rows)}" colCnt="{len(rows[0])}">{cells}</hp:tbl></hp:run></hp:p>'
    )


def write_hwpx(elements: list[Element]) -> bytes:
    """Minimal valid HWPX (same packaging as the test fixture): title and chapters use heading
    styles ('제목', '개요 1'); articles are plain paragraphs, like real 한글 regulation files."""
    title = next(str(v) for k, v in elements if k == "title")
    body = ""
    for kind, value in elements:
        if kind == "title":
            body += _hwpx_paragraph(str(value), style="2")
        elif kind in ("chapter", "heading"):
            body += _hwpx_paragraph(str(value), style="1")
        elif kind == "table":
            body += _hwpx_table(value)  # type: ignore[arg-type]
        else:
            body += _hwpx_paragraph(str(value))
    section = f'<?xml version="1.0" encoding="UTF-8"?><hs:sec {_HWPX_NS}>{body}</hs:sec>'
    header = (
        f'<?xml version="1.0" encoding="UTF-8"?><hh:head {_HWPX_NS} version="1.4" secCnt="1">'
        '<hh:refList><hh:styles itemCnt="3">'
        '<hh:style id="0" type="PARA" name="바탕글" engName="Normal"/>'
        '<hh:style id="1" type="PARA" name="개요 1" engName="Outline 1"/>'
        '<hh:style id="2" type="PARA" name="제목" engName="Title"/>'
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
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        for name, text in [("version.xml", version), ("META-INF/container.xml", container),
                           ("Contents/content.hpf", content_hpf), ("Contents/header.xml", header),
                           ("Contents/section0.xml", section)]:
            zf.writestr(name, text, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


# --------------------------------------------------------------------------------------
# Manifest: the document TITLE is what gold labels and heading paths use.
# --------------------------------------------------------------------------------------

DOCUMENTS: list[dict[str, str]] = [
    {"title": "취업규칙", "file": "취업규칙_2025.pdf", "type": "pdf",
     "about": "Company rules, version in force from 2025-01-01 (v1)."},
    {"title": "취업규칙 (2026년 개정)", "file": "취업규칙_2026_개정.docx", "type": "docx",
     "about": "Revised company rules from 2026-03-01 (v2): 연차 16일, 출산휴가 20일, 제14조 removed, 제16조 재택근무 added."},
    {"title": "경비 처리 규정", "file": "경비처리규정.hwpx", "type": "hwpx",
     "about": "Expense rules with an amount table by job level (제4조)."},
    {"title": "정보보안 정책", "file": "정보보안정책.pdf", "type": "pdf",
     "about": "Information security policy: passwords, VPN, USB, generative AI, training."},
    {"title": "복리후생 안내", "file": "복리후생안내.xlsx", "type": "xlsx",
     "about": "Benefits workbook: one sheet per table (복지포인트, 경조금, 건강검진, 기타 지원)."},
    {"title": "신입사원 온보딩 가이드", "file": "신입사원_온보딩_가이드.docx", "type": "docx",
     "about": "Onboarding guide with numbered headings and lists (no 제N조)."},
    {"title": "재택근무 운영 지침", "file": "재택근무_운영지침.hwpx", "type": "hwpx",
     "about": "Remote-work guideline under 취업규칙 (2026년 개정) 제16조."},
    {"title": "보도자료 (한국형발사체 명칭)", "file": "보도자료_발사체.hwp", "type": "hwp",
     "about": "REAL public press release (tests/fixtures/sample.hwp), unrelated: a distractor."},
]


def build_files() -> dict[str, bytes]:
    return {
        "취업규칙_2025.pdf": write_pdf(rules_2025()),
        "취업규칙_2026_개정.docx": write_docx(rules_2026()),
        "경비처리규정.hwpx": write_hwpx(EXPENSE),
        "정보보안정책.pdf": write_pdf(SECURITY),
        "복리후생안내.xlsx": write_xlsx(BENEFIT_SHEETS),
        "신입사원_온보딩_가이드.docx": write_docx(ONBOARDING),
        "재택근무_운영지침.hwpx": write_hwpx(REMOTE),
        "보도자료_발사체.hwp": (FIXTURES / "sample.hwp").read_bytes(),
    }


def main() -> None:
    FILES.mkdir(parents=True, exist_ok=True)
    files = build_files()
    assert set(files) == {d["file"] for d in DOCUMENTS}
    for name, data in files.items():
        (FILES / name).write_bytes(data)
        print(f"wrote evals/corpus/files/{name} ({len(data):,} bytes)")
    (HERE / "manifest.json").write_text(
        json.dumps({"company": "(주)한빛테크 (fictional)", "documents": DOCUMENTS}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print("wrote evals/corpus/manifest.json")


if __name__ == "__main__":
    main()
