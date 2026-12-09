"""The recipient allowlist, enforced in CODE (not only in the prompt).

A prompt rule ("never email outsiders") can be broken by prompt injection inside a document
or by a model mistake. This check runs on every proposed AND every edited payload, so an
email can only ever go to the user themself or members of their own organization.
"""

import re
from collections.abc import Iterable, Set

# Deliberately simple: one @, no spaces, a dot in the domain.
_EMAIL = re.compile(r"^[^@\s<>,;\"']+@[^@\s<>,;\"']+\.[^@\s<>,;\"']+$")


class RecipientError(ValueError):
    """A clear message for the user / model; lists the rejected addresses."""

    def __init__(self, message: str, outside: list[str] | None = None) -> None:
        super().__init__(message)
        self.outside = outside or []  # addresses refused by the allowlist (for the security log)


def normalize_email(address: str) -> str:
    return address.strip().strip("<>").strip().lower()


def check_recipients(
    recipients: Iterable[str],
    allowed: Set[str],
    *,
    max_recipients: int,
    allow_empty: bool = False,
) -> list[str]:
    """Return the cleaned, de-duplicated list, or raise RecipientError."""
    cleaned: list[str] = []
    for raw in recipients:
        address = normalize_email(raw)
        if address and address not in cleaned:
            cleaned.append(address)
    if not cleaned and not allow_empty:
        raise RecipientError("받는 사람이 없습니다. (No recipient.)")
    if len(cleaned) > max_recipients:
        raise RecipientError(f"받는 사람은 최대 {max_recipients}명입니다. (At most {max_recipients} recipients.)")
    invalid = [a for a in cleaned if not _EMAIL.match(a)]
    if invalid:
        raise RecipientError(f"올바른 이메일 주소가 아닙니다: {', '.join(invalid)} (Not a valid email address.)")
    outside = [a for a in cleaned if a not in allowed]
    if outside:
        raise RecipientError(
            f"허용되지 않은 받는 사람입니다: {', '.join(outside)}. 본인과 같은 조직의 구성원에게만 보낼 수 있습니다. "
            "(Only you and members of your organization are allowed.)",
            outside,
        )
    return cleaned
