"""Cloudflare Turnstile: is a browser with a person behind this upload?

The widget on the page gives the browser a one-time token. The SERVER asks Cloudflare if the token
is real: a bot that skips the page has no valid token. Checking only in the browser would prove
nothing, because the attacker controls the browser.
"""

import logging
from typing import Literal, Protocol

import httpx

logger = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
FAKE_TOKEN = "fake-turnstile-ok"  # noqa: S105 (LLM_MODE=fake only: CI and E2E tests work offline)
# What Cloudflare's testing site keys always hand out. Real secret keys refuse it.
DUMMY_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"  # noqa: S105

type Result = Literal["ok", "failed", "unavailable"]


class Verifier(Protocol):
    async def verify(self, token: str) -> Result: ...
    async def aclose(self) -> None: ...


class TurnstileVerifier:
    def __init__(self, secret: str, action: str, client: httpx.AsyncClient | None = None) -> None:
        """`action`: the page the token was made for ("lease", "career"). A token of one page is no good on another."""
        self._secret, self._action = secret, action
        self._client = client or httpx.AsyncClient(timeout=8.0)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def verify(self, token: str) -> Result:
        """The visitor's IP is optional for Cloudflare, so we do not send it."""
        if not token or len(token) > 2048:  # Cloudflare's documented maximum
            return "failed"
        try:
            response = await self._client.post(VERIFY_URL, data={"secret": self._secret, "response": token})
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("turnstile_unavailable error=%s", type(exc).__name__)
            return "unavailable"  # closed, not open: without a check there is no analysis
        if body.get("success") is True and body.get("action") in (self._action, "", None):
            return "ok"
        codes = [str(c)[:40] for c in body.get("error-codes", [])][:5]
        logger.warning("turnstile_refused codes=%s", codes)
        return "unavailable" if "invalid-input-secret" in codes or "internal-error" in codes else "failed"


class FakeVerifier:
    """LLM_MODE=fake: offline. Takes the page's own stub token (no site key) and Cloudflare's dummy token
    (testing site key), so local development works with either."""

    async def verify(self, token: str) -> Result:
        return "ok" if token in (FAKE_TOKEN, DUMMY_TOKEN) else "failed"

    async def aclose(self) -> None:
        return None
