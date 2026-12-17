"""How amounts, dates and percentages are written in the report (both languages)."""

import math
from datetime import date
from typing import get_args

from apps.lease.schemas import BuildingType, EncumbranceKind, LeaseType, Text

LEASE_TYPES: dict[LeaseType, Text] = {
    "jeonse": Text(ko="전세", en="jeonse, deposit only (전세)"),
    "wolse": Text(ko="월세", en="monthly rent (월세)"),
    "banjeonse": Text(ko="반전세", en="large deposit + monthly rent (반전세)"),
}
BUILDING_TYPES: dict[BuildingType, Text] = {
    "apartment": Text(ko="아파트", en="apartment (아파트)"),
    "villa": Text(ko="연립·다세대 (빌라)", en="villa, low-rise flats (연립·다세대)"),
    "officetel": Text(ko="오피스텔", en="officetel (오피스텔)"),
    "detached": Text(ko="단독·다가구", en="detached or multi-household house (단독·다가구)"),
    "other": Text(ko="기타", en="other (기타)"),
}
ENCUMBRANCES: dict[EncumbranceKind, Text] = {
    "seizure": Text(ko="압류", en="seizure (압류)"),
    "provisional_seizure": Text(ko="가압류", en="provisional seizure (가압류)"),
    "injunction": Text(ko="가처분", en="provisional injunction (가처분)"),
    "trust": Text(ko="신탁", en="trust (신탁)"),
    "auction": Text(ko="경매개시결정", en="start of an auction (경매)"),
    "provisional_registration": Text(ko="가등기", en="provisional registration (가등기)"),
    "tenant_registration": Text(ko="임차권등기", en="registered claim of an earlier tenant (임차권등기)"),
    "other": Text(ko="기타 등기", en="other entry (기타 등기)"),
}
assert set(LEASE_TYPES) == set(get_args(LeaseType.__value__))
assert set(BUILDING_TYPES) == set(get_args(BuildingType.__value__))
assert set(ENCUMBRANCES) == set(get_args(EncumbranceKind.__value__))


def won_ko(amount: int) -> str:
    """250000000 -> "2억 5,000만 원", 600000 -> "60만 원", 1234567 -> "1,234,567원"."""
    if amount == 0 or amount % 10_000:
        return f"{amount:,}원"
    eok, man = divmod(amount // 10_000, 10_000)
    return " ".join([f"{eok:,}억"] * bool(eok) + [f"{man:,}만"] * bool(man)) + " 원"


def won(amount: int) -> Text:
    return Text(ko=won_ko(amount), en=f"KRW {amount:,}")


def percent(ratio: float) -> Text:
    """Rounded DOWN: 79.99% is below the 80% limit, so it must not be shown as "80.0%"."""
    return Text.same(f"{math.floor(ratio * 1000 + 1e-9) / 10:.1f}%")


def day(value: date) -> Text:
    return Text(ko=f"{value.year}년 {value.month}월 {value.day}일", en=value.isoformat())


def area(value: float) -> Text:
    return Text.same(f"{value:g} m²")  # not the single character ㎡: the PDF font has no glyph for it
