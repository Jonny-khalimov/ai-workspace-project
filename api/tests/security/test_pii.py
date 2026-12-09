"""Offline: one shared PII masker for logs, Langfuse and the security_events table."""

import logging

import pytest

from core.observability.request_context import SafeLogFilter, new_request_id, reset_request_id, set_request_id
from core.security.pii import mask_pii, mask_value


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("문의: hong.gildong@example.co.kr", "문의: h***@example.co.kr"),
        ("연락처 010-1234-5678", "연락처 [PHONE]"),
        ("연락처 01012345678", "연락처 [PHONE]"),
        ("국제 +82 10-1234-5678", "국제 [PHONE]"),
        ("서울 02-123-4567", "서울 [PHONE]"),
        ("주민번호 900101-1234567", "주민번호 900101-*******"),
        ("카드 4111 1111 1111 1111", "카드 ****-****-****-1111"),
        ("Authorization: Bearer abcdefghijklmnop", "Authorization: Bearer [TOKEN]"),
        ("key gsk_abcdefghijklmnopqrstu", "key [TOKEN]"),
        ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "jwt [TOKEN]"),
    ],
)
def test_mask_pii(raw: str, masked: str) -> None:
    assert mask_pii(raw) == masked


@pytest.mark.parametrize(
    "keep",
    [
        "제10조 ① 15일의 유급휴가",  # article numbers
        "주문번호 1234567890123",  # 13 digits, not Luhn-valid -> not a card
        "2026-12-08 21:35:39",  # dates and times
        "버전 1.2.3",
    ],
)
def test_ordinary_text_is_left_alone(keep: str) -> None:
    assert mask_pii(keep) == keep


def test_mask_value_recurses() -> None:
    data = {"to": ["kim@corp.com"], "meta": {"phone": "010-9999-8888", "count": 3}}
    assert mask_value(data) == {"to": ["k***@corp.com"], "meta": {"phone": "[PHONE]", "count": 3}}


def test_log_filter_masks_messages_and_adds_the_request_id() -> None:
    token = set_request_id(new_request_id("abc12345-request"))
    try:
        record = logging.LogRecord("app", logging.INFO, __file__, 1, "invite sent to %s", ("lee@corp.com",), None)
        assert SafeLogFilter().filter(record)
        assert record.getMessage() == "invite sent to l***@corp.com"
        assert record.request_id == "abc12345-request"  # type: ignore[attr-defined]
    finally:
        reset_request_id(token)


def test_bad_incoming_request_ids_are_replaced() -> None:
    assert new_request_id("ok-request-id-123") == "ok-request-id-123"
    replaced = new_request_id("<script>alert(1)</script>")
    assert replaced != "<script>alert(1)</script>" and len(replaced) == 32
