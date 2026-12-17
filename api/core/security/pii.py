"""Mask personal data before it reaches logs, Langfuse or the security_events table.

One function, used everywhere: `mask_pii(text)`. It replaces
  - email addresses            hong@example.com      -> h***@example.com
  - Korean phone numbers       010-1234-5678 / 01012345678 / +82 10-1234-5678 / 02-123-4567
  - 주민등록번호 (RRN)           900101-1234567        -> 900101-*******
  - card-like numbers          4111 1111 1111 1111   -> ****-****-****-1111 (Luhn-checked)
  - access tokens              JWTs, "Bearer ...", sk-/gsk_/sb_secret_ style API keys -> [TOKEN]

Masking is a safety net, not a licence to log content: we still never log prompts,
document text or email bodies (only sizes, ids and counts).
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

# JWT: three base64url parts; the first two start with "ey" (base64 of '{"').
_JWT = re.compile(r"\bey[A-Za-z0-9_-]{8,}\.ey[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
# Provider-style secret keys: sk-..., gsk_..., sb_secret_..., pk-lf-/sk-lf- (Langfuse), re_ (Resend), AIza (Google).
_API_KEY = re.compile(
    r"\b(?:sk|pk)-(?:lf-)?[A-Za-z0-9_-]{16,}|\bgsk_[A-Za-z0-9]{16,}|\bsb_(?:secret|publishable)_[A-Za-z0-9_-]{8,}"
    r"|\bre_[A-Za-z0-9_]{16,}|\bAIza[A-Za-z0-9_-]{30,}"
)
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# 주민등록번호: YYMMDD-[1-8]NNNNNN (the 7th digit is 1-8: century + sex / foreigner).
_RRN = re.compile(r"(?<!\d)(\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))[ ]?-?[ ]?[1-8]\d{6}(?!\d)")
# Korean phones: mobile 01X, Seoul 02, regional 0XX, 070; separators -, space, . or none; optional +82.
_PHONE = re.compile(r"(?<![\d-])(?:\+82[-\s.]?0?|0)(?:1[016789]|2|[3-6][1-5]|70)[-\s.]?\d{3,4}[-\s.]?\d{4}(?![\d-])")
# 13-19 digits, maybe grouped (cards). Luhn-checked, so order numbers etc. are left alone.
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    if not 13 <= len(digits) <= 19 or not _luhn_ok(digits):
        return match.group(0)
    return f"****-****-****-{digits[-4:]}"


def mask_pii(text: str) -> str:
    """Return `text` with emails, phones, RRNs, card numbers and tokens masked."""
    if not text:
        return text
    text = _JWT.sub("[TOKEN]", text)
    text = _BEARER.sub(r"\1[TOKEN]", text)
    text = _API_KEY.sub("[TOKEN]", text)
    text = _EMAIL.sub(r"\1***@\2", text)
    text = _RRN.sub(r"\1-*******", text)  # before cards/phones: 13 digits could look like either
    text = _CARD.sub(_mask_card, text)
    text = _PHONE.sub("[PHONE]", text)
    return text


# Digits in 3+ groups joined by hyphens: how Korean bank accounts are written (110-123-456789).
_ACCOUNT = re.compile(r"(?<![\d-])\d{2,6}(?:-\d{1,8}){2,3}(?![\d-])")
# 13 digits with a partly hidden second half, as a registry prints them: 800101-1******
_PARTIAL_RRN = re.compile(r"(?<!\d)\d{6}\s?-\s?[1-8][*●xX]{2,6}")


def mask_document_ids(text: str) -> str:
    """mask_pii plus the numbers found in contracts: bank accounts and half-hidden 주민등록번호.

    Not part of mask_pii: in logs, "2026-12-16-0001" may be a harmless id. A date (8 digits) stays."""
    text = _PARTIAL_RRN.sub("[ID]", mask_pii(text))
    return _ACCOUNT.sub(lambda m: "[ACCOUNT]" if sum(c.isdigit() for c in m.group(0)) >= 10 else m.group(0), text)


def mask_value(value: Any) -> Any:
    """mask_pii for nested JSON-like data (dicts, lists, strings); other values unchanged."""
    if isinstance(value, str):
        return mask_pii(value)
    if isinstance(value, Mapping):
        return {k: mask_value(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [mask_value(v) for v in value]
    return value
