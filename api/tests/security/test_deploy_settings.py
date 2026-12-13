"""Offline: production deploy details (client IP behind Cloud Run, demo email mode)."""

import pytest
from starlette.requests import Request

from app.config import Settings
from core.email import DemoSender, OutgoingEmail, create_email_sender
from core.ratelimit import client_ip

pytestmark = pytest.mark.anyio


def request_with(forwarded: list[str], peer: str = "10.0.0.9") -> Request:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


def test_without_proxy_the_tcp_peer_is_the_client() -> None:
    assert client_ip(request_with(["6.6.6.6"]), hops=0) == "10.0.0.9"  # a header alone is never trusted


def test_behind_one_proxy_the_rightmost_entry_is_the_client() -> None:
    # The client wrote "6.6.6.6" itself; Cloud Run's front end appended the real address.
    assert client_ip(request_with(["6.6.6.6, 203.0.113.7"]), hops=1) == "203.0.113.7"
    assert client_ip(request_with(["6.6.6.6", "203.0.113.7"]), hops=1) == "203.0.113.7"  # repeated headers


def test_a_spoofed_header_cannot_change_the_rate_limit_key() -> None:
    a = client_ip(request_with(["1.1.1.1, 203.0.113.7"]), hops=1)
    b = client_ip(request_with(["2.2.2.2, 203.0.113.7"]), hops=1)
    assert a == b == "203.0.113.7"


def test_missing_header_falls_back_to_the_peer() -> None:
    assert client_ip(request_with([]), hops=1) == "10.0.0.9"


async def test_demo_email_sends_nothing_and_says_so() -> None:
    sender = create_email_sender(Settings(_env_file=None, email_provider="demo"))  # type: ignore[call-arg]
    assert isinstance(sender, DemoSender) and sender.provider == "demo"
    message_id = await sender.send(OutgoingEmail(to=["a@example.com"], subject="s", body="b"))
    assert message_id.startswith("demo-")
