"""SSRF: an address from a stranger must never make our server read an internal one."""

import httpx
import pytest

from core.career.portfolio.fake_web import SITE, fake_resolver, fake_web
from core.security.safe_fetch import FetchLimits, SafeFetcher, SafeFetchError, is_public

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0",  # noqa: S104
    "100.64.0.1", "224.0.0.1", "255.255.255.255",
    "::1", "::", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "not-an-ip",
])  # fmt: skip
def test_private_addresses(address: str) -> None:
    assert not is_public(address)


def test_public_addresses() -> None:
    assert is_public("93.184.216.34") and is_public("2606:4700::1111")


async def reason(url: str, *, resolver=fake_resolver, web=fake_web, limits: FetchLimits | None = None) -> str:  # type: ignore[no-untyped-def]
    seen: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return web(request)

    fetcher = SafeFetcher(limits, resolver=resolver, transport=httpx.MockTransport(transport))
    try:
        with pytest.raises(SafeFetchError) as error:
            await fetcher.get_text(url)
    finally:
        await fetcher.aclose()
    assert not any("169.254" in u or "10.0.0.5" in u for u in seen)  # not even a connection
    return error.value.reason


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://portfolio.sample-dev.test/", "gopher://portfolio.sample-dev.test/", "javascript:alert(1)", "//portfolio.sample-dev.test",
    "http://localhost/", "http://internal.sample-dev.test/", "http://169.254.169.254/latest/meta-data",
    "https://portfolio.sample-dev.test:8443/", "http://portfolio.sample-dev.test:5432/", "https://user:pass@portfolio.sample-dev.test/",
    "http://redirect.sample-dev.test/",  # public, but it redirects to the metadata address
])  # fmt: skip
async def test_blocked(url: str) -> None:
    assert await reason(url) == "blocked"


async def test_one_private_address_among_public_ones_is_blocked() -> None:
    async def mixed(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.5"]

    assert await reason(SITE, resolver=mixed) == "blocked"


async def test_the_connection_goes_to_the_checked_address() -> None:
    """DNS rebinding: the second lookup would say 127.0.0.1. There is no second lookup."""
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])
    targets: list[tuple[str, str]] = []

    async def rebinding(host: str, port: int) -> list[str]:
        return next(answers)

    def web(request: httpx.Request) -> httpx.Response:
        targets.append((request.url.host, request.headers["host"]))
        return fake_web(request)

    fetcher = SafeFetcher(resolver=rebinding, transport=httpx.MockTransport(web))
    page = await fetcher.get_text(SITE)
    await fetcher.aclose()
    assert "주문" in page.text and targets == [("93.184.216.34", "portfolio.sample-dev.test")]


async def test_limits() -> None:
    def huge(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html="x" * 2_000_000)

    def binary(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x00", headers={"content-type": "application/octet-stream"})

    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": SITE + "/again"})

    assert await reason(SITE, web=huge) == "too_large"
    assert await reason(SITE, web=binary) == "not_text"
    assert await reason(SITE, web=loop) == "refused"
    assert await reason("https://dead.sample-dev.test/") == "unreachable"
