"""전세가율: what is this home worth, and how big is the deposit compared with that?

    1. address -> 법정동 code (juso.go.kr). Several different places found = we do not choose one.
    2. real sales of the same building type in that district, last 12 months (data.go.kr).
    3. comparable sales: the same building (same lot number or name, area ±10%), or else the same
       dong with a similar area (±15%, at least 3 sales).
    4. estimated value = median price per m² x the contract's area. The median ignores one strange
       deal (a sale inside a family, a typing mistake); an average would not.

No comparable sale = no value. The report then says so; it never shows a guess.
"""

import asyncio
import logging
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from apps.lease.market import SERVICES, Address, Market, MarketError, Sale
from apps.lease.schemas import BuildingType, Comparable, ContractFacts, Valuation

logger = logging.getLogger(__name__)

SAME_BUILDING_AREA = 0.10
NEARBY_AREA = 0.15
DETACHED_AREA = 0.30  # whole houses differ much more than flats
NEARBY_MIN_DEALS = 3
SHOWN = 10


@dataclass(frozen=True)
class Selection:
    basis: Literal["same_building", "nearby"]
    sales: list[Sale]  # newest first


def months_back(today: date, count: int) -> list[str]:
    """["202612", "202611", ...]: the current month and the ones before it."""
    index = today.year * 12 + today.month - 1
    return [f"{(index - i) // 12}{(index - i) % 12 + 1:02d}" for i in range(count)]


def _name(value: str | None) -> str:
    return re.sub(r"[\s()\-.]|아파트|오피스텔|빌라", "", value or "").lower()


def _similar(area: float, target: float, tolerance: float) -> bool:
    return abs(area - target) <= target * tolerance


def select_comparables(sales: Sequence[Sale], address: Address, kind: BuildingType, area: float) -> Selection | None:
    local = sorted((s for s in sales if s.dong == address.dong), key=lambda s: s.deal_date, reverse=True)
    if kind != "detached":  # 단독·다가구: the API hides a part of the lot number
        name = _name(address.building)
        same = [
            s for s in local
            if (s.jibun == address.jibun or (len(name) >= 2 and _name(s.name) == name))
            and _similar(s.area_m2, area, SAME_BUILDING_AREA)
        ]
        if same:
            return Selection("same_building", same)
    tolerance = DETACHED_AREA if kind == "detached" else NEARBY_AREA
    nearby = [s for s in local if _similar(s.area_m2, area, tolerance)]
    return Selection("nearby", nearby) if len(nearby) >= NEARBY_MIN_DEALS else None


def estimate_value(sales: Sequence[Sale], area: float) -> int:
    """Median price per m² x area, rounded to 10,000 won."""
    per_m2 = statistics.median(s.price / s.area_m2 for s in sales)
    return round(per_m2 * area / 10_000) * 10_000


async def value_home(market: Market, contract: ContractFacts, *, today: date, months: int = 12) -> Valuation:
    if not contract.address:
        return Valuation(status="no_address", months=months)
    kind = contract.building_type
    if kind is None or kind not in SERVICES:
        return Valuation(status="unsupported_type", months=months)
    if contract.area_m2 is None:
        return Valuation(status="no_area", months=months)

    try:
        found = await market.resolve(contract.address)
    except MarketError as exc:
        return Valuation(status="api_quota" if exc.kind == "quota" else "api_error", months=months)
    if not found:
        return Valuation(status="address_not_found", months=months)
    if len({(a.adm_cd, a.jibun) for a in found}) > 1:
        return Valuation(status="address_ambiguous", months=months)
    address = found[0]

    results = await asyncio.gather(
        *(market.sales(kind, address.district, m) for m in months_back(today, months)), return_exceptions=True
    )
    sales: list[Sale] = []
    errors: list[MarketError] = []
    for result in results:
        if isinstance(result, MarketError):
            errors.append(result)
        elif isinstance(result, BaseException):
            raise result
        else:
            sales += result
    if len(errors) > months // 2:  # most of the year is missing: do not judge from the rest
        quota = any(e.kind == "quota" for e in errors)
        return Valuation(status="api_quota" if quota else "api_error", months=months, resolved_address=address.full)

    selection = select_comparables(sales, address, kind, contract.area_m2)
    if selection is None:
        return Valuation(status="no_deals", months=months, incomplete=bool(errors), resolved_address=address.full)
    return Valuation(
        status="ok", basis=selection.basis, estimated_value=estimate_value(selection.sales, contract.area_m2),
        comparables=[
            Comparable(name=s.name, dong=s.dong, jibun=s.jibun, area_m2=s.area_m2, floor=s.floor, built=s.built,
                       deal_date=s.deal_date, price=s.price, direct=s.direct)
            for s in selection.sales[:SHOWN]
        ],
        deals_used=len(selection.sales), months=months, incomplete=bool(errors), resolved_address=address.full,
    )  # fmt: skip
