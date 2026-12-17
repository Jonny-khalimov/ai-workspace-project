"""juso.go.kr and data.go.kr without a network (LLM_MODE=fake): the answers are XML and JSON in the
format of the real APIs, and they go through the real parsers.

The fictional district 가상구 (code 99999) has sales for the two addresses of the sample contracts
(core/llm/providers/fake_lease.py). Every other address is "not found".
"""

from apps.lease.market import Address, OnCall, Sale, parse_juso, parse_sales, search_keyword
from apps.lease.schemas import BuildingType

ADM_CD = "9999910100"


def juso_json(keyword: str) -> dict[str, object]:
    rows = []
    for jibun, building in (("123-45", "가상빌라"), ("200", "가상아파트")):
        if f"가상동 {jibun}" in keyword:
            main, _, sub = jibun.partition("-")
            rows.append({"admCd": ADM_CD, "lnbrMnnm": main, "lnbrSlno": sub or "0", "emdNm": "가상동", "liNm": "",
                         "bdNm": building, "jibunAddr": f"서울특별시 가상구 가상동 {jibun} {building}"})
    return {"results": {"common": {"errorCode": "0", "errorMessage": "정상", "totalCount": str(len(rows))}, "juso": rows}}


def _item(fields: dict[str, object]) -> str:
    return "<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in fields.items()) + "</item>"


def sales_xml(kind: BuildingType, month: str) -> bytes:
    """Per month: one sale in the sample building (every second month), one neighbour, one cancelled."""
    year, number = int(month[:4]), int(month[4:])
    base = {"umdNm": "가상동", "dealYear": year, "dealMonth": number, "dealingGbn": "중개거래", "buildYear": 2012}
    items: list[str] = []
    if kind == "villa":
        if number % 2 == 0:
            items.append(_item({**base, "mhouseNm": "가상빌라", "jibun": "123-45", "excluUseAr": "59.8", "dealDay": 10,
                                "dealAmount": f"{31_500 + number * 50:,}", "floor": 2, "cdealType": ""}))
        items.append(_item({**base, "mhouseNm": "이웃빌라", "jibun": "130-1", "excluUseAr": "58.2", "dealDay": 3,
                            "dealAmount": "33,000", "floor": 3, "cdealType": ""}))
        items.append(_item({**base, "mhouseNm": "가상빌라", "jibun": "123-45", "excluUseAr": "59.8", "dealDay": 5,
                            "dealAmount": "90,000", "floor": 4, "cdealType": "O"}))
    if kind == "apartment":
        items.append(_item({**base, "aptNm": "가상아파트", "jibun": "200", "excluUseAr": "84.9", "dealDay": 7,
                            "dealAmount": f"{59_000 + number * 100:,}", "floor": 9, "cdealType": ""}))
    return (
        '<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>000</resultCode><resultMsg>OK</resultMsg>'
        f"</header><body><items>{''.join(items)}</items><numOfRows>1000</numOfRows><pageNo>1</pageNo>"
        f"<totalCount>{len(items)}</totalCount></body></response>"
    ).encode()


class FakeMarket:
    def __init__(self, on_call: OnCall) -> None:
        self.on_call = on_call

    async def resolve(self, address: str) -> list[Address]:
        await self.on_call("juso", "ok", 0)
        return parse_juso(juso_json(search_keyword(address)))

    async def sales(self, kind: BuildingType, district: str, month: str) -> list[Sale]:
        await self.on_call(f"molit_{kind}", "ok", 0)
        return parse_sales(sales_xml(kind, month), kind)[0] if district == ADM_CD[:5] else []

    async def aclose(self) -> None:
        return None
