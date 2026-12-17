"""Addresses, real sale prices and the choice of comparable sales. No network."""

import json
from datetime import date
from typing import Any

import httpx
import pytest

from apps.lease.fake_market import juso_json, sales_xml
from apps.lease.market import (
    JUSO_URL,
    Address,
    MarketError,
    PublicDataMarket,
    Sale,
    parse_juso,
    parse_sales,
    search_keyword,
    without_building,
)
from apps.lease.schemas import BuildingType
from apps.lease.valuation import estimate_value, months_back, select_comparables, value_home
from tests.lease.conftest import TODAY, contract

pytestmark = pytest.mark.anyio
HOME = Address(full="서울특별시 가상구 가상동 123-45 가상빌라", adm_cd="9999910100", dong="가상동", jibun="123-45", building="가상빌라")


def sale(price: int, **changes: Any) -> Sale:
    values: dict[str, Any] = {"name": "가상빌라", "dong": "가상동", "jibun": "123-45", "area_m2": 60.0, "deal_date": date(2026, 6, 1)}
    return Sale(price=price, **{**values, **changes})


# --- comparable sales --------------------------------------------------------------------------


def test_same_building_wins_over_the_neighbours() -> None:
    sales = [sale(300), *(sale(900, jibun="1-1", name="옆집") for _ in range(5))]
    found = select_comparables(sales, HOME, "villa", 59.8)
    assert found and found.basis == "same_building" and [s.price for s in found.sales] == [300]


def test_same_name_in_the_same_dong_counts_as_the_same_complex() -> None:
    """A big complex has several lot numbers."""
    found = select_comparables([sale(300, jibun="124", name="가상 빌라(A동)"), sale(310, jibun="124", name="가상 빌라")], HOME, "villa", 60)
    assert found and [s.price for s in found.sales] == [310]
    assert select_comparables([sale(300, jibun="9", dong="다른동")], HOME, "villa", 60) is None


def test_another_size_in_the_same_building_is_not_comparable() -> None:
    assert select_comparables([sale(300, area_m2=84.9)], HOME, "villa", 59.8) is None
    assert select_comparables([sale(300, area_m2=65.0)], HOME, "villa", 59.8) is not None


def test_nearby_needs_three_sales() -> None:
    neighbours = [sale(300 + i, jibun=f"{i}", name=f"이웃{i}") for i in range(3)]
    assert select_comparables(neighbours[:2], HOME, "villa", 60) is None
    found = select_comparables(neighbours, HOME, "villa", 60)
    assert found and found.basis == "nearby" and len(found.sales) == 3


def test_detached_houses_are_only_compared_nearby() -> None:
    """The API masks the lot number of houses (1**), so "the same building" cannot be proven."""
    houses = [sale(900, jibun="123-45", name="다가구", area_m2=200 + i) for i in range(3)]
    found = select_comparables(houses, HOME, "detached", 200)
    assert found and found.basis == "nearby"


def test_estimate_is_the_median_price_per_m2() -> None:
    sales = [sale(300_000_000), sale(320_000_000), sale(9_000_000_000)]  # one mistake does not matter
    assert estimate_value(sales, 60.0) == 320_000_000
    assert estimate_value(sales[:2], 30.0) == 155_000_000


def test_months_back_crosses_the_year() -> None:
    assert months_back(date(2026, 2, 10), 4) == ["202602", "202601", "202512", "202511"]


# --- the two APIs ------------------------------------------------------------------------------


@pytest.mark.parametrize(("address", "keyword"), [
    ("서울특별시 가상구 가상동 123-45 가상빌라 101동 1203호", "서울특별시 가상구 가상동 123-45 가상빌라"),
    ("경기도 가상시 가상1동 12-3 제3층 제302호", "경기도 가상시 가상1동 12-3"),
    ("부산 가상구 가상동 1-2번지 외 1필지 가동 301호", "부산 가상구 가상동 1-2"),
    ("서울 가상구 가상대로 110 (가상동) 지하1층", "서울 가상구 가상대로 110"),
    ("<script>%=;'\" 가상동 1", "script 가상동 1"),
])  # fmt: skip
def test_search_keyword(address: str, keyword: str) -> None:
    assert search_keyword(address) == keyword


def test_without_building() -> None:
    assert without_building("서울 가상구 가상동 123-45 가상빌라") == "서울 가상구 가상동 123-45"
    assert without_building("서울 가상구 가상대로 110 가상타워") == "서울 가상구 가상대로 110"


def test_parse_sales_drops_cancelled_deals() -> None:
    sales, total = parse_sales(sales_xml("villa", "202612"), "villa")
    assert total == 3 and len(sales) == 2
    assert sales[0].price == 321_000_000 and sales[0].area_m2 == 59.8 and sales[0].deal_date == date(2026, 12, 10)


@pytest.mark.parametrize(("data", "kind"), [
    (b"<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>", "quota"),
    (b"<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>", "error"),
    (b"Unexpected errors", "error"),
])  # fmt: skip
def test_api_errors(data: bytes, kind: str) -> None:
    with pytest.raises(MarketError) as error:
        parse_sales(data, "villa")
    assert error.value.kind == kind


def test_juso_error_is_not_an_empty_result() -> None:
    with pytest.raises(MarketError):
        parse_juso({"results": {"common": {"errorCode": "E0001"}, "juso": None}})


class FakeServer:
    """httpx transport that plays both APIs and counts the requests."""

    def __init__(self, fail_months: set[str] = frozenset(), body: bytes | None = None) -> None:  # type: ignore[assignment]
        self.requests: list[httpx.Request] = []
        self.fail_months, self.body = fail_months, body
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url).startswith(JUSO_URL):
            return httpx.Response(200, text=json.dumps(juso_json(request.url.params["keyword"])))
        month = request.url.params["DEAL_YMD"]
        if month in self.fail_months:
            return httpx.Response(500)
        kind: BuildingType = "villa" if "RHTrade2" in str(request.url) else "apartment"
        return httpx.Response(200, content=self.body or sales_xml(kind, month))

    def market(self) -> PublicDataMarket:
        async def on_call(api: str, status: str, latency_ms: int) -> None:
            self.calls.append((api, status))

        return PublicDataMarket("juso-key", "molit-key", on_call, client=httpx.AsyncClient(transport=httpx.MockTransport(self)))


VILLA = contract(address="서울특별시 가상구 가상동 123-45 가상빌라 101동 302호", building_type="villa", area_m2=59.8)


async def test_value_home_and_cache() -> None:
    server = FakeServer()
    market = server.market()
    value = await value_home(market, VILLA, today=TODAY)
    assert value.status == "ok" and value.basis == "same_building" and value.estimated_value == 318_500_000
    assert value.deals_used == 6 and value.comparables[0].deal_date == date(2026, 12, 10)
    assert len(server.requests) == 13  # 1 address + 12 months
    assert server.requests[0].url.params["keyword"] == "서울특별시 가상구 가상동 123-45 가상빌라"  # no unit number
    assert all("keyword" not in r.url.params and r.url.params["LAWD_CD"] == "99999" for r in server.requests[1:])
    await value_home(market, VILLA, today=TODAY)
    assert len(server.requests) == 13  # all from the cache
    assert set(server.calls) == {("juso", "ok"), ("molit_villa", "ok")}


async def test_a_few_missing_months_are_reported_many_are_an_error() -> None:
    some = await value_home(FakeServer({"202611"}).market(), VILLA, today=TODAY)
    assert some.status == "ok" and some.incomplete
    most = await value_home(FakeServer(set(months_back(TODAY, 8))).market(), VILLA, today=TODAY)
    assert most.status == "api_error" and most.estimated_value is None


async def test_quota_error() -> None:
    server = FakeServer(body=b"<r><returnReasonCode>22</returnReasonCode></r>")
    assert (await value_home(server.market(), VILLA, today=TODAY)).status == "api_quota"
    assert ("molit_villa", "quota") in server.calls


@pytest.mark.parametrize(("changes", "status"), [
    ({"address": None}, "no_address"), ({"address": "서울 어딘가 1"}, "address_not_found"),
    ({"building_type": None}, "unsupported_type"), ({"building_type": "other"}, "unsupported_type"),
    ({"area_m2": None}, "no_area"), ({"area_m2": 150.0}, "no_deals"),
    ({"address": "가상동 123-45 가상동 200"}, "address_ambiguous"),
])  # fmt: skip
async def test_no_guessing(changes: dict[str, Any], status: str) -> None:
    value = await value_home(FakeServer().market(), VILLA.model_copy(update=changes), today=TODAY)
    assert value.status == status and value.estimated_value is None


async def test_the_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect", request=request)

    server = FakeServer()
    market = server.market()
    market.client = httpx.AsyncClient(transport=httpx.MockTransport(broken))
    assert (await value_home(market, VILLA, today=TODAY)).status == "api_error"
    assert "juso-key" not in caplog.text and "가상동" not in caplog.text
