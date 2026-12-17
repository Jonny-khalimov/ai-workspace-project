from collections.abc import Callable
from datetime import date
from typing import Any

import pytest

from app.config import Settings
from apps.lease.checklist import get_checklist
from apps.lease.rules import CheckContext, Thresholds
from apps.lease.schemas import Clause, ContractFacts, FieldMeta, Mortgage, RegistryFacts, Valuation
from apps.lease.service import LeaseService
from core.llm.gateway import LLMGateway

TODAY = date(2026, 12, 16)

GOOD_CLAUSES = [
    "임대인은 임차인이 전입신고와 확정일자를 받은 다음 날까지 저당권 등 담보권을 설정하지 않는다.",
    "임대인은 국세 및 지방세 납세증명서를 잔금일 전에 임차인에게 제시한다.",
    "임차인의 귀책사유 없이 전세보증금반환보증 가입이 거절되면 계약을 해제하고 계약금을 즉시 반환한다.",
]


class SilentEvents:
    """LeaseEvents without a database."""

    def __init__(self) -> None:
        self.pool = None
        self.seen: list[tuple[str, str, str]] = []

    async def record(self, kind: str, name: str = "", status: str = "ok", latency_ms: int | None = None) -> None:
        self.seen.append((kind, name, status))

    async def data_call(self, api: str, status: str, latency_ms: int) -> None:
        await self.record("data_api", api, status, latency_ms)


def contract(**changes: Any) -> ContractFacts:
    """A contract without a problem."""
    values: dict[str, Any] = {
        "lease_type": "jeonse", "address": "서울특별시 가상구 가상동 200", "building_type": "apartment", "area_m2": 84.9,
        "deposit": 300_000_000, "down_payment": 30_000_000, "down_payment_date": date(2026, 12, 1),
        "balance": 270_000_000, "balance_date": date(2027, 1, 15), "start_date": date(2027, 1, 15),
        "end_date": date(2029, 1, 14), "landlord": "김철수", "tenant": "홍길동",
        "clauses": [Clause(text=t) for t in GOOD_CLAUSES],
    }  # fmt: skip
    return ContractFacts(**{**values, **changes})


def registry(**changes: Any) -> RegistryFacts:
    return RegistryFacts(**{"owners": ["김철수"], "issue_date": date(2026, 12, 10), **changes})


def mortgage(claim: int | None, **changes: Any) -> Mortgage:
    return Mortgage(max_claim=claim, **changes)


type MakeContext = Callable[..., CheckContext]


@pytest.fixture
def ctx() -> MakeContext:
    def make(c: ContractFacts | None = None, r: RegistryFacts | None = None, value: int | None = 600_000_000,
             **changes: Any) -> CheckContext:
        valuation = (Valuation(status="ok", basis="same_building", estimated_value=value, deals_used=5)
                     if value else Valuation(status="no_deals"))
        return CheckContext(**{
            "contract": c or contract(), "contract_meta": {"deposit": FieldMeta(state="high", page=1)},
            "registry": r, "registry_meta": {}, "valuation": valuation, "today": TODAY,
            "thresholds": Thresholds(), "checklist": get_checklist(), **changes,
        })  # fmt: skip

    return make


@pytest.fixture
def service() -> LeaseService:
    settings = Settings(_env_file=None, llm_mode="fake")  # type: ignore[call-arg]
    service = LeaseService(settings, LLMGateway.from_settings(settings), None, today=lambda: TODAY)  # type: ignore[arg-type]
    events = SilentEvents()
    service.events = events  # type: ignore[assignment]
    service.market.on_call = events.data_call  # type: ignore[attr-defined]
    return service
