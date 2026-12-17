"""Fetch a web address that a STRANGER gave us, without becoming their tool (SSRF protection).

SSRF = server-side request forgery. Our server can reach places that the visitor cannot: localhost,
the database, the cloud's metadata address 169.254.169.254 with its secret keys. Without checks,
"my portfolio: http://169.254.169.254/..." would make the server read them for the visitor.

    1. only http and https, only ports 80 and 443, no user:password@ in the address
    2. WE resolve the name, and every address it has must be public
    3. we connect to exactly the address we checked. Asking DNS again would allow "DNS rebinding":
       public at the check, private a moment later
    4. redirects are followed by hand, at most a few, and each one goes through 1-3 again
    5. limits on size and total time; only text; no cookies, no login data, no proxy settings
    6. what arrives is text for the reader. Nothing is executed, no script, no browser
"""

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

logger = logging.getLogger(__name__)

type Reason = Literal["blocked", "not_found", "unreachable", "timeout", "too_large", "not_text", "refused"]
type Resolver = Callable[[str, int], Awaitable[list[str]]]

PORTS = {"http": 80, "https": 443}
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown")
USER_AGENT = "Mozilla/5.0 (compatible; portfolio-reader/1.0)"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
# is_global says yes to these, but they carry an IPv4 address inside, which could be a private one.
_TUNNELS = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")))


class SafeFetchError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True)
class FetchLimits:
    max_bytes: int = 500_000
    timeout_s: float = 8.0
    max_redirects: int = 3


@dataclass(frozen=True)
class Page:
    url: str  # after redirects
    content_type: str
    text: str


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:  # ::ffff:127.0.0.1
            return is_public(str(ip.ipv4_mapped))
        if any(ip in network for network in _TUNNELS):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback or ip.is_link_local)


async def resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(item[4][0]) for item in found))


class SafeFetcher:
    """`resolver` and `transport` are only replaced in tests and in fake mode."""

    def __init__(self, limits: FetchLimits | None = None, *, resolver: Resolver = resolve,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.limits = limits or FetchLimits()
        self._resolve = resolver
        # trust_env=False: a proxy from the environment would do its own DNS lookup and skip our check.
        self._client = httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                         timeout=self.limits.timeout_s, cookies=None)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _checked(self, url: str) -> tuple[str, dict[str, str], str]:
        """(address with the checked IP in it, headers, host name). Raises for anything that is not public."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise SafeFetchError("blocked") from exc
        host = (parts.hostname or "").rstrip(".")
        if parts.scheme not in PORTS or not host or parts.username is not None or parts.password is not None or len(url) > 2000:
            raise SafeFetchError("blocked")
        expected = PORTS[parts.scheme]
        if port not in (None, expected):
            raise SafeFetchError("blocked")
        try:
            host = host if ":" in host else host.encode("idna").decode()
            addresses = await self._resolve(host, expected)
        except (OSError, UnicodeError) as exc:
            raise SafeFetchError("unreachable") from exc
        # ALL addresses, not only the first: a name with one public and one private address is a trick.
        if not addresses or not all(is_public(a) for a in addresses):
            logger.warning("safe_fetch_blocked reason=address")
            raise SafeFetchError("blocked")
        address = next((a for a in addresses if ":" not in a), addresses[0])
        netloc = f"[{address}]" if ":" in address else address
        return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, "")), {"Host": f"[{host}]" if ":" in host else host}, host

    async def _open(self, url: str) -> tuple[httpx.Response, str]:
        """The final response (body not read yet) and its address. The caller closes it."""
        for _ in range(self.limits.max_redirects + 1):
            target, headers, host = await self._checked(url)
            request = self._client.build_request(
                "GET", target,
                # "identity": no compression, so a few KB cannot turn into gigabytes.
                headers={**headers, "User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9", "Accept-Encoding": "identity"},
                # The certificate is checked against the NAME, although we connect to the address.
                extensions={"sni_hostname": host},
            )
            response = await self._client.send(request, stream=True)
            if response.status_code not in _REDIRECTS:
                return response, url
            location = response.headers.get("location", "")
            await response.aclose()
            if not location:
                raise SafeFetchError("unreachable")
            url = urljoin(url, location)
        raise SafeFetchError("refused")  # too many redirects

    async def get_text(self, url: str) -> Page:
        try:
            async with asyncio.timeout(self.limits.timeout_s):
                response, final = await self._open(url)
                try:
                    return await self._read(response, final)
                finally:
                    await response.aclose()
        except TimeoutError as exc:
            raise SafeFetchError("timeout") from exc
        except httpx.TimeoutException as exc:
            raise SafeFetchError("timeout") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise SafeFetchError("unreachable") from exc

    async def _read(self, response: httpx.Response, url: str) -> Page:
        if response.status_code in (404, 410):
            raise SafeFetchError("not_found")
        if response.status_code >= 400:
            raise SafeFetchError("refused")
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind not in TEXT_TYPES or response.headers.get("content-encoding", "identity").lower() != "identity":
            raise SafeFetchError("not_text")
        data = bytearray()
        async for chunk in response.aiter_bytes(16_384):  # the Content-Length header can lie: count ourselves
            data += chunk
            if len(data) > self.limits.max_bytes:
                raise SafeFetchError("too_large")
        encoding = response.charset_encoding or "utf-8"
        try:
            text = bytes(data).decode(encoding, errors="replace")
        except LookupError:
            text = bytes(data).decode("utf-8", errors="replace")
        return Page(url=url, content_type=kind, text=text)

    async def works(self, url: str) -> bool | None:
        """Does the link open? None = we may not look (blocked) or the site refuses robots."""
        try:
            async with asyncio.timeout(self.limits.timeout_s):
                response, _ = await self._open(url)
                await response.aclose()
        except SafeFetchError as exc:
            return False if exc.reason == "unreachable" else None
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL):
            return False
        if response.status_code in (401, 403, 405, 429):
            return None
        return response.status_code < 400
