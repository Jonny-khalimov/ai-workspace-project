"""Signed data instead of stored data.

The server keeps NOTHING about a visitor, so the browser carries the state: a session token after
the upload, and the report itself. An HMAC signature (SHA-256, secret key) proves that we made
them and that nobody changed them. Signing is not encryption: the browser can read everything, and
that is fine, because it is the visitor's own data.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class SignatureInvalidError(Exception):
    """Changed, made with another key, or expired."""


class Signable(Protocol):
    """A report (a pydantic model with a creation time)."""

    @property
    def created_at(self) -> datetime: ...
    def model_dump_json(self) -> str: ...


@dataclass(frozen=True)
class Signer:
    key: bytes
    ttl_s: int
    clock: Callable[[], float] = time.time

    @classmethod
    def from_secret(cls, secret: str | None, ttl_s: int, label: bytes) -> "Signer":
        """The key is derived from TURNSTILE_SECRET_KEY (one secret less to configure). Without it
        (fake mode) a random key per process is enough. `label`: one key per feature, so a signature of
        one page never counts on another."""
        if not secret:
            return cls(secrets.token_bytes(32), ttl_s)
        return cls(hmac.new(secret.encode(), label, hashlib.sha256).digest(), ttl_s)

    def _mac(self, purpose: str, data: bytes) -> str:
        return hmac.new(self.key, purpose.encode() + b"\0" + data, hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        payload = json.dumps({"id": secrets.token_hex(16), "exp": int(self.clock()) + self.ttl_s}).encode()
        return f"{base64.urlsafe_b64encode(payload).decode()}.{self._mac('session', payload)}"

    def read_session(self, token: str) -> str:
        """The session id."""
        try:
            encoded, mac = token.split(".")
            payload = base64.urlsafe_b64decode(encoded.encode())
        except ValueError as exc:  # also binascii.Error and UnicodeEncodeError
            raise SignatureInvalidError from exc
        if not hmac.compare_digest(mac.encode(), self._mac("session", payload).encode()):
            raise SignatureInvalidError
        data = json.loads(payload)
        if data["exp"] < self.clock():
            raise SignatureInvalidError
        return str(data["id"])

    def sign_report(self, report: Signable) -> str:
        return self._mac("report", report.model_dump_json().encode())

    def check_report(self, report: Signable, signature: str) -> None:
        if not hmac.compare_digest(signature.encode(), self.sign_report(report).encode()):
            raise SignatureInvalidError
        if report.created_at.timestamp() + self.ttl_s < self.clock():
            raise SignatureInvalidError
