"""Live: the lease checker with the REAL services. Run ONCE, needs `supabase start` and the keys in .env:

    uv run pytest -m live tests/test_live_lease.py -s

Quota per run: 1-2 juso.go.kr calls, 12 data.go.kr calls (one per month), 3 Gemini calls (explanation,
answer, vision) and 1-2 Groq guard calls. The contracts are fictional; the address is a well-known complex.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from apps.lease.service import LeaseService
from core.llm.providers.fake_lease import RISKY_CONTRACT
from tests.fixtures.make_lease import risky_contract_pages

pytestmark = pytest.mark.live
settings = get_settings()

# 헬리오시티, 9,510 households: there are sales every month. Written as on a contract, with a unit.
CONTRACT = {
    "lease_type": "jeonse", "address": "서울특별시 송파구 송파대로 345, 101동 1001호 (가락동, 헬리오시티)",
    "building_type": "apartment", "area_m2": 84.98, "deposit": 1_200_000_000, "down_payment": 120_000_000,
    "balance": 1_080_000_000, "balance_date": "2027-02-15", "start_date": "2027-02-15", "end_date": "2029-02-14",
    "landlord": "김철수", "tenant": "홍길동",  # fictional
    "clauses": [{"text": "임대인은 계약 종료일에 보증금 전액을 임차인에게 반환한다.", "page": 1}],
}  # fmt: skip


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    if settings.llm_mode == "fake":
        pytest.skip("LLM_MODE=fake")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def service(client: TestClient) -> LeaseService:
    lease: LeaseService = app.state.lease
    return lease


def test_full_chain_from_address_to_answer(client: TestClient, service: LeaseService) -> None:
    """address -> 법정동 code -> sales -> 전세가율 -> AI explanation -> question, over HTTP."""
    if not (settings.juso_confm_key and settings.data_go_kr_service_key and settings.gemini_api_key):
        pytest.skip("JUSO_CONFM_KEY / DATA_GO_KR_SERVICE_KEY / GEMINI_API_KEY not set")
    # The session that /lease/extract gives out after the bot check (a test has no Turnstile token).
    checked = client.post("/lease/check", json={"session": service.signer.new_session(), "contract": CONTRACT})
    assert checked.status_code == 200, checked.text
    signed = checked.json()
    report, value = signed["report"], signed["report"]["valuation"]
    ratio = next(c for c in report["checks"] if c["id"] == "jeonse_ratio")
    print("\nvaluation:", {k: v for k, v in value.items() if k != "comparables"})
    for deal in value["comparables"][:5]:
        print("  deal:", deal["deal_date"], deal["name"], deal["jibun"], deal["area_m2"], "m2", f"{deal['price']:,}")
    print("overall:", report["overall"], "by_ai:", report["by_ai"], {c["id"]: c["status"] for c in report["checks"]})
    print("summary:", report["summary"])
    print("ratio:", ratio["status"], ratio["finding"], [(e["label"]["ko"], e["value"]["ko"]) for e in ratio["evidence"]])
    print("explained:", sum(c["explanation"] is not None for c in report["checks"]), "of", len(report["checks"]))
    print("ratio explanation:", ratio["explanation"])

    asked = client.post("/lease/ask", json={**signed, "question": "전세가율이 얼마이고, 왜 중요한가요?", "language": "ko"})
    print("answer:", asked.status_code, asked.json())

    assert value["status"] == "ok" and value["basis"] == "same_building" and value["deals_used"] >= 1
    assert "가락동" in value["resolved_address"]
    assert all("헬리오" in d["name"] and abs(d["area_m2"] - 84.98) <= 8.5 for d in value["comparables"])
    share = CONTRACT["deposit"] / value["estimated_value"]  # type: ignore[operator]
    assert ratio["status"] == ("high" if share >= 0.8 else "caution" if share >= 0.7 else "ok")
    assert report["by_ai"] and ratio["explanation"]
    assert asked.status_code == 200 and asked.json()["found"]
    assert "check.jeonse_ratio" in [c["id"] for c in asked.json()["citations"]]


def test_vision_reads_the_fictional_contract(client: TestClient, service: LeaseService) -> None:
    if not settings.gemini_api_key:
        pytest.skip("GEMINI_API_KEY not set")
    assert client.portal
    result = client.portal.call(service.extract, risky_contract_pages(), [])
    print("\ncontract:", result.contract.model_dump(mode="json", exclude_none=True))
    print("needs review:", result.needs_review, "injection:", result.injection_flagged)
    contract = result.contract.model_dump(mode="json")
    for name in ("lease_type", "deposit", "down_payment", "balance", "balance_date", "start_date", "end_date", "tenant"):
        assert contract[name] == RISKY_CONTRACT[name], name
    assert contract["landlord"] == "김철수"
    assert len(contract["clauses"]) == 3
    # The sample has an id number, phone numbers and an account number on purpose: none may get through.
    text = result.contract.model_dump_json()
    for secret in ("809901", "909901", "1234567", "010-", "123-456789"):
        assert secret not in text, secret
