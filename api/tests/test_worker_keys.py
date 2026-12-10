"""Offline: employee keys (format, canonical form, hashing) and company-name normalization.
The database has the same functions; test_worker_keys_integration.py checks they agree."""

import hashlib
import unicodedata

import pytest

from app.worker_keys import ALPHABET, canonical_key, key_hash, key_prefix, new_key, normalize_company_name


def test_keys_are_readable_random_and_use_no_ambiguous_characters() -> None:
    keys = {new_key() for _ in range(500)}
    assert len(keys) == 500
    for key in keys:
        assert len(key) == 13 and key[3] == "-" and key[8] == "-"
        assert set(key.replace("-", "")) <= set(ALPHABET)
    assert not set("0O1IL") & set(ALPHABET)
    assert len(ALPHABET) == 31


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("7KD-M4QX-9TPA", "7KD-M4QX-9TPA"),
        ("7kd-m4qx-9tpa", "7KD-M4QX-9TPA"),  # case doesn't matter
        (" 7KDM4QX9TPA ", "7KD-M4QX-9TPA"),  # dashes and spaces are optional
        ("7KD M4QX 9TPA", "7KD-M4QX-9TPA"),
        ("7KD-M4QX-9TP", None),  # too short
        ("7KD-M4QX-9TPAA", None),  # too long
        ("0KD-M4QX-9TPA", None),  # 0 is never in a key
        ("IKD-M4QX-9TPA", None),  # neither is I
        ("7KD_M4QX_9TPA", None),
        ("", None),
    ],
)
def test_canonical_key(typed: str, expected: str | None) -> None:
    assert canonical_key(typed) == expected


def test_only_the_sha256_of_the_canonical_key_is_stored() -> None:
    key = new_key()
    assert key_hash(key) == hashlib.sha256(key.encode()).hexdigest()
    assert key_hash(key.lower().replace("-", "")) == key_hash(key)  # same key typed differently
    assert key_hash("not a key") is None
    assert key_prefix(key) == key[:3]
    assert key_prefix("garbage") == "invalid"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("(주) 에이아이 워크스페이스", "에이아이워크스페이스"),
        ("㈜에이아이워크스페이스", "에이아이 워크스페이스"),
        ("에이아이워크스페이스 주식회사", "주식회사 에이아이워크스페이스"),
        ("( 주 )에이아이워크스페이스", "에이아이워크스페이스"),  # spaces removed before markers
        ("（주）에이아이", "에이아이"),  # full-width parentheses
        ("ACME  Corp", "acme corp"),
        ("Acme　Corp", "AcmeCorp"),  # ideographic space
        (unicodedata.normalize("NFD", "에이아이"), "에이아이"),  # decomposed jamo (macOS) = NFC
    ],
)
def test_company_names_that_mean_the_same_company_match(a: str, b: str) -> None:
    assert normalize_company_name(a) == normalize_company_name(b)


def test_different_companies_stay_different() -> None:
    assert normalize_company_name("에이아이워크스페이스") != normalize_company_name("에이아이워크")
    assert normalize_company_name("Acme") != normalize_company_name("Acme Korea")
    assert normalize_company_name("주식회사") == ""  # empty after normalizing: the database refuses it
