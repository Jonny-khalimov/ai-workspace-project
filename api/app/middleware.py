"""One pure-ASGI middleware for every HTTP request (works with streaming responses too):

  1. Request ID: X-Request-ID in (if sane) and out; stored in a ContextVar so every log line
     and Langfuse trace of this request carries it. Step 13: also a fresh UsageContext, so every
     LLM call of this request is attributed to the user/conversation the route binds.
  2. Body size limit: JSON bodies are small (default 256 KB); uploads (POST /documents) have
     their own limit. Checked from Content-Length AND while reading (chunked bodies lie).
  3. Security headers on every API response.
  4. Last line of defence for errors: an unexpected exception becomes
       500 {"detail": {"code": "internal_error", "message": "...", "request_id": "..."}}
     The user never sees a stack trace or an SQL error; the full error is in the server log
     under the same request id.

Added BEFORE CORSMiddleware, so it runs inside it: our 413/500 responses still get CORS headers
and the browser can read the friendly message.
"""

import json
import logging
from collections.abc import Collection

from fastapi import HTTPException
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.observability.request_context import new_request_id, reset_request_id, set_request_id
from core.observability.usage import reset_usage, start_usage

logger = logging.getLogger("app.errors")

INTERNAL_ERROR_MESSAGE = "Something went wrong on our side. Please try again. (요청을 처리하지 못했습니다. 다시 시도해 주세요.)"
# Paths of the interactive API docs (local only): they load Swagger UI from a CDN, so they get no CSP.
DOCS_PATHS = ("/docs", "/redoc")


class BodyTooLargeError(HTTPException):
    def __init__(self, limit_bytes: int) -> None:
        super().__init__(413, {"code": "body_too_large", "message": f"The request body is too large (max {limit_bytes // 1024} KB)."})


def security_headers(path: str, *, production: bool) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cross-Origin-Opener-Policy": "same-origin",
    }
    if not path.startswith(DOCS_PATHS):
        # An API returns data, never pages: nothing may run, load or frame it.
        headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    if production:
        headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return headers


class RequestContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int,
        upload_max_bytes: int,
        upload_paths: Collection[str] = ("/documents",),
        production: bool = False,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.upload_max_bytes = upload_max_bytes
        self.upload_paths = set(upload_paths)
        self.production = production

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = new_request_id(headers.get("x-request-id"))
        token = set_request_id(request_id)
        usage_token = start_usage()
        path: str = scope.get("path", "")
        is_upload = scope.get("method") == "POST" and path.rstrip("/") in self.upload_paths
        limit = self.upload_max_bytes if is_upload else self.max_body_bytes
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                out = MutableHeaders(scope=message)
                out["X-Request-ID"] = request_id
                for key, value in security_headers(path, production=self.production).items():
                    if key not in out:
                        out[key] = value
                if "cache-control" not in out:
                    out["Cache-Control"] = "no-store"  # API data is per user: never cache it
            await send(message)

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLargeError(limit)
            return message

        try:
            length = headers.get("content-length")
            if length and length.isdigit() and int(length) > limit:
                await self._json(send_with_headers, 413, BodyTooLargeError(limit).detail)
                return
            await self.app(scope, limited_receive, send_with_headers)
        except BodyTooLargeError as exc:
            if not started:
                await self._json(send_with_headers, 413, exc.detail)
        except Exception:
            # Full details (with the same request id) in the server log only.
            logger.exception("unhandled_error method=%s path=%s", scope.get("method"), path)
            if not started:
                await self._json(send_with_headers, 500, {
                    "code": "internal_error", "message": INTERNAL_ERROR_MESSAGE, "request_id": request_id,
                })
            # If the response had started (a stream), there is nothing left to send safely.
        finally:
            reset_usage(usage_token)
            reset_request_id(token)

    @staticmethod
    async def _json(send: Send, status: int, detail: object) -> None:
        body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})


class TrustedHostExceptHealth:
    """TrustedHostMiddleware for every request except GET /health.

    Cloud Run's startup probe calls /health from inside the platform, and Google does not
    document which Host header it sends. /health returns only "ok" (no data, no database),
    so letting it through with any Host is harmless; every other path is still checked.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: list[str]) -> None:
        self.app = app
        self.checked = TrustedHostMiddleware(app, allowed_hosts=allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/health" and scope["method"] in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        await self.checked(scope, receive, send)
