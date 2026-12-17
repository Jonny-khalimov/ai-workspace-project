"""Two free public APIs: juso.go.kr (address -> 법정동 code) and data.go.kr (real sale prices).

Only the address goes to juso.go.kr, and only the 5-digit district code and the month go to
data.go.kr. Results are cached in MEMORY: sale prices are public data, but the fact that somebody
asked for an address is not, so nothing about a request is written to the database.

data.go.kr, MOLIT 실거래가 APIs (checked 2026-12-16): one request = one district and one month, XML,
10,000 requests per day and API on a development account. An error is an answer too: "quota used
up" and "server down" become a status in the report, never a guessed price.
"""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol

import httpx
from lxml import etree

from apps.lease.schemas import BuildingType
from core.ingestion.xml_safety import SAFE_XML_PARSER
from core.retrieval.cache import LRUCache

logger = logging.getLogger(__name__)

JUSO_URL = "https://business.juso.go.kr/addrlink/addrLinkApi.do"
MOLIT_URL = "https://apis.data.go.kr/1613000"
# building type -> (service, operation, name field, area field)
SERVICES: dict[BuildingType, tuple[str, str, str, str]] = {
    "apartment": ("RTMSDataSvcAptTrade", "getRTMSDataSvcAptTrade", "aptNm", "excluUseAr"),
    "villa": ("RTMSDataSvcRHTrade2", "getRTMSDataSvcRHTrade2", "mhouseNm", "excluUseAr"),
    "officetel": ("RTMSDataSvcOffiTrade", "getRTMSDataSvcOffiTrade", "offiNm", "excluUseAr"),
    "detached": ("RTMSDataSvcSHTrade", "getRTMSDataSvcSHTrade", "houseType", "totalFloorAr"),
}
ROWS = 1000
MAX_PAGES = 3  # 3,000 sales per district and month is more than any district has
CONCURRENCY = 4
TIMEOUT_S = 10.0
QUOTA_CODES = ("22",)  # LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR


class MarketError(Exception):
    def __init__(self, kind: Literal["error", "quota"]) -> None:
        super().__init__(kind)
        self.kind: Literal["error", "quota"] = kind


@dataclass(frozen=True)
class Address:
    full: str
    adm_cd: str  # 10-digit 법정동 code
    dong: str
    jibun: str  # "123-45" or "123"
    building: str

    @property
    def district(self) -> str:
        return self.adm_cd[:5]  # LAWD_CD


@dataclass(frozen=True)
class Sale:
    name: str | None
    dong: str
    jibun: str | None
    area_m2: float
    price: int  # won
    deal_date: date
    floor: str | None = None
    built: int | None = None
    direct: bool = False


type OnCall = Callable[[str, str, int], Awaitable[None]]  # (api name, status, latency in ms)


class Market(Protocol):
    async def resolve(self, address: str) -> list[Address]: ...
    async def sales(self, kind: BuildingType, district: str, month: str) -> list[Sale]: ...
    async def aclose(self) -> None: ...


def search_keyword(address: str) -> str:
    """The contract's address without unit, floor and brackets (juso.go.kr finds buildings, not units)."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", address)
    text = re.sub(r"[%=><\[\]'\";,]|외\s*\d+\s*필지", " ", text)  # special characters are refused by the API
    text = re.sub(r"(?<=\d)\s*번지", " ", text)
    # From the first unit on ("101동 1203호", "제3층 제302호", "지하1층"); "가상1동 12-3" must stay.
    text = re.split(r"\s(?:제?\s?(?:지하\s?)?[A-Za-z\d]+\s?(?:층|호)|제?\s?[A-Za-z\d]+동(?=\s|$)|[가나다라마바사]동(?=\s+\S*호))", f" {text} ", maxsplit=1)[0]
    return re.sub(r"\s+", " ", text).strip()[:80]


def without_building(keyword: str) -> str:
    """Up to the lot or road number: a misread building name must not hide a correct address."""
    match = re.match(r".*?(?:동|리|가|로|길)\s+(?:산\s*)?\d+(?:-\d+)?(?=\s|$)", keyword)
    return match.group(0) if match else keyword


def parse_juso(body: dict[str, Any]) -> list[Address]:
    results = body.get("results") or {}
    common = results.get("common") or {}
    code = str(common.get("errorCode", ""))
    if code != "0":
        logger.warning("juso_error code=%s", code[:10])  # never the message: it may repeat the address
        raise MarketError("error")
    found: list[Address] = []
    for row in results.get("juso") or []:
        adm_cd, main, sub = (str(row.get(k) or "") for k in ("admCd", "lnbrMnnm", "lnbrSlno"))
        if not re.fullmatch(r"\d{10}", adm_cd):
            continue
        jibun = main if sub in ("", "0") else f"{main}-{sub}"
        address = Address(
            full=str(row.get("jibunAddr") or row.get("roadAddr") or "").strip()[:300], adm_cd=adm_cd,
            dong=" ".join(p for p in (str(row.get("emdNm") or ""), str(row.get("liNm") or "")) if p),
            jibun=jibun, building=str(row.get("bdNm") or "").strip(),
        )  # fmt: skip
        if address not in found:
            found.append(address)
    return found


def _int(text: str | None) -> int | None:
    digits = re.sub(r"[,\s]", "", text or "")
    return int(digits) if digits.isdigit() else None


def parse_sales(data: bytes, kind: BuildingType) -> tuple[list[Sale], int]:
    """(sales, total count). Cancelled deals (해제) are dropped: they are not real prices."""
    _, _, name_field, area_field = SERVICES[kind]
    try:
        root = etree.fromstring(data, SAFE_XML_PARSER)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise MarketError("error") from exc
    code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or ""
    if code.strip("0"):  # "000" / "00" = normal
        logger.warning("molit_error code=%s", code[:10])
        raise MarketError("quota" if code in QUOTA_CODES else "error")
    sales: list[Sale] = []
    for item in root.iterfind(".//item"):
        def get(field: str, item: Any = item) -> str:
            return (item.findtext(field) or "").strip()

        price, year, month, day = (_int(get(f)) for f in ("dealAmount", "dealYear", "dealMonth", "dealDay"))
        try:
            area = float(get(area_field))
            deal_date = date(year or 0, month or 0, day or 0)
        except ValueError:
            continue
        if not price or area <= 0 or get("cdealType"):
            continue
        sales.append(Sale(name=get(name_field) or None, dong=get("umdNm"), jibun=get("jibun") or None, area_m2=area,
                          price=price * 10_000, deal_date=deal_date, floor=get("floor") or None,
                          built=_int(get("buildYear")), direct=get("dealingGbn") == "직거래"))
    return sales, _int(root.findtext(".//totalCount")) or 0


class PublicDataMarket:
    """The real APIs."""

    def __init__(self, juso_key: str | None, molit_key: str | None, on_call: OnCall, *, cache_ttl_s: float = 86400,
                 client: httpx.AsyncClient | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.juso_key, self.molit_key = juso_key, molit_key
        self.on_call = on_call
        self.client = client or httpx.AsyncClient(timeout=TIMEOUT_S)
        self.ttl, self.clock = cache_ttl_s, clock
        self._addresses: LRUCache[str, tuple[float, list[Address]]] = LRUCache(200)
        self._sales: LRUCache[tuple[str, str, str], tuple[float, list[Sale]]] = LRUCache(240)
        self._slots = asyncio.Semaphore(CONCURRENCY)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _call[T](
        self, name: str, url: str, params: dict[str, str | int], parse: Callable[[httpx.Response], T]
    ) -> T:
        """One request, recorded without content. Errors never contain the URL (it holds the key)."""
        started, status = time.monotonic(), "error"
        try:
            response = await self.client.get(url, params=params)
            if response.status_code == 429:
                raise MarketError("quota")
            # data.go.kr explains a wrong key or a used-up quota in XML, also with a 4xx/5xx code.
            result = parse(response)
            status = "ok"
            return result
        except MarketError as exc:
            status = exc.kind
            raise
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.warning("market_api_failed api=%s error=%s", name, type(exc).__name__)
            raise MarketError("error") from None
        finally:
            await self.on_call(name, status, int((time.monotonic() - started) * 1000))

    async def resolve(self, address: str) -> list[Address]:
        keyword = search_keyword(address)
        if not keyword:
            return []
        shorter = without_building(keyword)
        return await self._find(keyword) or (await self._find(shorter) if shorter != keyword else [])

    async def _find(self, keyword: str) -> list[Address]:
        cached = self._addresses.get(keyword)
        if cached and self.clock() - cached[0] < self.ttl:
            return cached[1]
        if not self.juso_key:
            raise MarketError("error")
        found = await self._call("juso", JUSO_URL, {
            "confmKey": self.juso_key, "currentPage": 1, "countPerPage": 10, "keyword": keyword, "resultType": "json",
        }, lambda response: parse_juso(response.json()))  # fmt: skip
        self._addresses.put(keyword, (self.clock(), found))
        return found

    async def sales(self, kind: BuildingType, district: str, month: str) -> list[Sale]:
        key = (kind, district, month)
        cached = self._sales.get(key)
        if cached and self.clock() - cached[0] < self.ttl:
            return cached[1]
        if not self.molit_key:
            raise MarketError("error")
        service, operation, _, _ = SERVICES[kind]
        found: list[Sale] = []
        async with self._slots:
            for page in range(1, MAX_PAGES + 1):
                rows, total = await self._call(f"molit_{kind}", f"{MOLIT_URL}/{service}/{operation}", {
                    "serviceKey": self.molit_key, "LAWD_CD": district, "DEAL_YMD": month,
                    "pageNo": page, "numOfRows": ROWS,
                }, lambda response: parse_sales(response.content, kind))  # fmt: skip
                found += rows
                if page * ROWS >= total:
                    break
        self._sales.put(key, (self.clock(), found))
        return found
