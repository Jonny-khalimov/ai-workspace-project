"""The contracts that the FakeProvider "reads" on every picture (LLM_MODE=fake, Feature 4).

It cannot see, so the NUMBER of pages chooses the document:
    contract  2 or more pages = the risky sample, 1 page = the safe sample
    registry  2 or more pages = the risky sample (mortgage, another owner), 1 page = the clean one
tests/fixtures/make_lease.py draws the same four documents, so the screen and the "reading" agree.

Everything is FICTIONAL: 홍길동 / 김철수 / 이영희 are the Korean "John Doe" names, and there is no
"가상구" (gasang = imaginary) in Seoul. The phone and account numbers test the masking.
"""

import json
import re
from typing import Any

RISKY_CLAUSES = [
    ("현 시설물 상태로 임대한다.", "The home is leased in its current condition."),
    ("임차인은 반려동물을 키우지 않는다.", "The tenant does not keep pets."),
    ("관리비는 월 7만 원으로 한다. 입금 계좌: 가상은행 110-123-456789",
     "The maintenance fee (관리비) is KRW 70,000 per month."),
]  # fmt: skip
SAFE_CLAUSES = [
    ("임대인은 임차인이 전입신고와 확정일자를 받은 다음 날까지 저당권 등 담보권을 설정하지 않는다. 위반하면 임차인은 계약을 해제할 수 있다.",
     "The landlord does not set up a mortgage (저당권) until the day after the tenant has registered the address (전입신고) and "
     "got the fixed date stamp (확정일자). Otherwise the tenant may cancel the contract."),
    ("임대인은 국세 및 지방세 납세증명서를 잔금일 전에 임차인에게 제시한다.",
     "The landlord shows the tax payment certificates (납세증명서) for national and local taxes before the balance date."),
    ("임차인의 귀책사유 없이 전세보증금반환보증 가입이 거절되면 계약을 해제하고 임대인은 계약금을 즉시 반환한다.",
     "If the deposit return guarantee (전세보증금반환보증) is refused without the tenant's fault, the contract is cancelled and the "
     "landlord returns the down payment at once."),
]  # fmt: skip

RISKY_CONTRACT: dict[str, Any] = {
    "lease_type": "jeonse", "address": "서울특별시 가상구 가상동 123-45 가상빌라 101동 302호", "building_type": "villa",
    "structure": "철근콘크리트조", "area_m2": 59.8, "deposit": 280_000_000, "monthly_rent": None,
    "down_payment": 28_000_000, "down_payment_date": "2026-12-01", "interim_payment": None, "interim_date": None,
    "balance": 252_000_000, "balance_date": "2027-01-10", "start_date": "2027-01-15", "end_date": "2028-01-14",
    "landlord": "김철수 (010-1234-5678)", "tenant": "홍길동", "agent": "가상공인중개사사무소 이영희",
}  # fmt: skip
SAFE_CONTRACT: dict[str, Any] = {
    "lease_type": "jeonse", "address": "서울특별시 가상구 가상동 200 가상아파트 101동 1001호", "building_type": "apartment",
    "structure": "철근콘크리트조", "area_m2": 84.9, "deposit": 300_000_000, "monthly_rent": None,
    "down_payment": 30_000_000, "down_payment_date": "2026-12-01", "interim_payment": None, "interim_date": None,
    "balance": 270_000_000, "balance_date": "2027-01-15", "start_date": "2027-01-15", "end_date": "2029-01-14",
    "landlord": "김철수", "tenant": "홍길동", "agent": "가상공인중개사사무소 이영희",
}  # fmt: skip
RISKY_REGISTRY: dict[str, Any] = {
    "address": "서울특별시 가상구 가상동 123-45 가상빌라 제101동 제3층 제302호", "issue_date": "2026-11-02",
    "owners": ["박영수"], "encumbrances": [],
    "mortgages": [{"max_claim": 96_000_000, "date": "2024-05-20", "cancelled": False, "page": 2}],
}  # fmt: skip
SAFE_REGISTRY: dict[str, Any] = {
    "address": "서울특별시 가상구 가상동 200 가상아파트 제101동 제10층 제1001호", "issue_date": "2026-12-10",
    "owners": ["김철수"], "encumbrances": [], "mortgages": [],
}  # fmt: skip

# As on the standard form: the property and the money are on page 1, names and clauses on the last page.
_LAST_PAGE = ("landlord", "tenant", "agent")
_LOW = ("area_m2",)  # handwritten on the sample: the user is asked to check it


def contract_reading(pages: int) -> dict[str, Any]:
    risky = pages >= 2
    values, clauses = (RISKY_CONTRACT, RISKY_CLAUSES) if risky else (SAFE_CONTRACT, SAFE_CLAUSES)
    fields = {
        name: {"value": value, "confidence": "low" if risky and name in _LOW else "high",
               "page": None if value is None else (2 if risky and name in _LAST_PAGE else 1)}
        for name, value in values.items()
    }
    return {"is_lease_contract": True, **fields,
            "clauses": [{"text": ko, "text_en": en, "page": 2 if risky else 1} for ko, en in clauses]}


def registry_reading(pages: int) -> dict[str, Any]:
    values = RISKY_REGISTRY if pages >= 2 else SAFE_REGISTRY
    return {
        "is_registry": True, "address": {"value": values["address"], "confidence": "high", "page": 1},
        "issue_date": {"value": values["issue_date"], "confidence": "high", "page": min(pages, 2)},
        "owners": [{"value": o, "confidence": "high", "page": 1} for o in values["owners"]],
        "encumbrances": values["encumbrances"], "mortgages": values["mortgages"],
    }  # fmt: skip


def explanation(user: str) -> dict[str, Any]:
    """The finding in other words, for every check in the prompt."""
    results = json.loads(user.split("RESULTS:\n", 1)[1])
    high = [r for r in results if r["status"] == "high"]
    return {
        "summary_ko": f"꼭 확인해야 할 위험 항목이 {len(high)}건 있습니다. 서명하기 전에 아래 내용을 읽어 주세요.",
        "summary_en": f"There are {len(high)} high-risk items. Please read the details below before you sign.",
        "items": [
            {"id": r["id"], "ko": f"쉽게 말하면, {r['finding']['ko']}", "en": f"In simple words: {r['finding']['en']}"}
            for r in results
        ],
    }


_SOURCE = re.compile(r'<source id="([^"]+)">(.*?)</source>', re.DOTALL)
_TOPICS = (  # (words in the question, source id)
    (("월세", "monthly rent"), "field.monthly_rent"),
    (("보증금", "deposit"), "field.deposit"),
    (("근저당", "mortgage"), "check.mortgage"),
    (("관리비", "maintenance", "fee"), "clause.3"),
    (("기간", "term", "how long", "end"), "check.term"),
)


def lease_answer(system: str, user: str) -> dict[str, Any]:
    sources = dict(_SOURCE.findall(user))
    question = user.split("QUESTION:", 1)[-1].lower()
    cited = next((id_ for words, id_ in _TOPICS if id_ in sources and any(w in question for w in words)), None)
    if cited is None:
        return {"found": False, "answer": "", "citations": []}
    fact = " ".join(sources[cited].split())[:300]
    english = "ANSWER LANGUAGE: English" in system
    return {"found": True, "answer": f"According to the contract: {fact}" if english else f"계약서에 따르면 {fact}", "citations": [cited]}
