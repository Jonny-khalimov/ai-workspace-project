"""Offline: request ids, body limits, friendly 500s, security headers, 429s, production config."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings, production_problems
from app.middleware import INTERNAL_ERROR_MESSAGE, RequestContextMiddleware
from core.auth import CurrentUser, get_current_user
from core.ratelimit import Limit, MemoryRateLimiter, get_rate_limiter, limit
from core.observability.request_context import get_request_id

pytestmark = pytest.mark.anyio


def hardened_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware, max_body_bytes=1024, upload_max_bytes=10 * 1024)

    @app.get("/ok")
    def ok() -> dict[str, str | None]:
        return {"request_id": get_request_id()}

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("SELECT secret FROM users -- leaked internals")

    @app.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.post("/documents")
    async def upload(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(hardened_app(), raise_server_exceptions=False)


def test_request_id_is_created_or_kept(client: TestClient) -> None:
    fresh = client.get("/ok")
    assert fresh.headers["X-Request-ID"] == fresh.json()["request_id"] and len(fresh.json()["request_id"]) == 32
    kept = client.get("/ok", headers={"X-Request-ID": "trace-from-web-123"})
    assert kept.headers["X-Request-ID"] == "trace-from-web-123" == kept.json()["request_id"]


def test_security_headers_on_api_responses(client: TestClient) -> None:
    h = client.get("/ok").headers
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert h["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert h["Cache-Control"] == "no-store"
    assert "Strict-Transport-Security" not in h  # HSTS only in production (https)


def test_unexpected_error_is_friendly_with_request_id(client: TestClient) -> None:
    res = client.get("/boom")
    assert res.status_code == 500
    detail = res.json()["detail"]
    assert detail["code"] == "internal_error" and detail["message"] == INTERNAL_ERROR_MESSAGE
    assert detail["request_id"] == res.headers["X-Request-ID"]
    assert "SELECT" not in res.text and "Traceback" not in res.text


def test_body_limit_for_json_but_not_for_uploads(client: TestClient) -> None:
    assert client.post("/echo", content=b"x" * 1000).status_code == 200
    too_big = client.post("/echo", content=b"x" * 2000)
    assert too_big.status_code == 413 and too_big.json()["detail"]["code"] == "body_too_large"
    assert client.post("/documents", content=b"x" * 5000).status_code == 200  # uploads have their own limit
    assert client.post("/documents", content=b"x" * 20_000).status_code == 413


def test_chunked_body_without_content_length_is_still_limited(client: TestClient) -> None:
    def chunks() -> Any:
        for _ in range(5):
            yield b"x" * 500

    assert client.post("/echo", content=chunks()).status_code == 413


# ---- rate limits --------------------------------------------------------------------------


def limited_app(limiter: MemoryRateLimiter, settings: Settings) -> TestClient:
    app = FastAPI()
    user = CurrentUser(user_id=uuid4(), email="u@example.com", claims={})

    @app.get("/search", dependencies=[Depends(limit("search_minute"))])
    def search() -> dict[str, bool]:
        return {"ok": True}

    app.dependency_overrides.update({
        get_current_user: lambda: user, get_rate_limiter: lambda: limiter, get_settings: lambda: settings,
    })
    return TestClient(app)


def test_429_with_retry_after_and_a_code_for_the_ui() -> None:
    settings = Settings(search_rate_limit_per_minute=2)
    client = limited_app(MemoryRateLimiter(clock=lambda: 30.0), settings)
    assert [client.get("/search").status_code for _ in range(2)] == [200, 200]
    res = client.get("/search")
    assert res.status_code == 429
    assert res.headers["Retry-After"] == "30"  # until the minute window ends
    assert res.json()["detail"] == {
        "code": "rate_limited", "message": "Too many requests. Please try again in 30 seconds.",
        "retry_after": 30, "limit": "search_minute",
    }


async def test_memory_limiter_counts_per_key_and_window() -> None:
    now = [0.0]
    limiter = MemoryRateLimiter(clock=lambda: now[0])
    day = Limit("chat_day", 3, 86400)
    assert [(await limiter.hit(day, "a")).allowed for _ in range(4)] == [True, True, True, False]
    assert (await limiter.hit(day, "b")).allowed
    now[0] = 86400.0
    assert (await limiter.hit(day, "a")).allowed


# ---- production configuration ------------------------------------------------------------

SAFE_PRODUCTION: dict[str, Any] = {
    "environment": "production",
    "llm_mode": "real",  # explicit: CI exports LLM_MODE=fake, which would leak in from the environment
    "supabase_url": "https://abc.supabase.co",
    "supabase_publishable_key": "sb_publishable_x",
    "database_url": "postgresql://postgres.abc:pw@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres?sslmode=require",
    "app_url": "https://app.example.com",
    "cors_origins": ["https://app.example.com"],
    "allowed_hosts": ["api.example.com"],
    "gemini_api_key": "test-key",
    "email_provider": "resend",
    "resend_api_key": "re_test",
    "debug": False,
}


def test_safe_production_settings_start() -> None:
    settings = Settings(_env_file=None, **SAFE_PRODUCTION)  # type: ignore[call-arg]
    assert settings.is_production and production_problems(settings) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"cors_origins": ["*"]}, "CORS_ORIGINS"),
        ({"debug": True}, "DEBUG"),
        ({"allowed_hosts": ["*"]}, "ALLOWED_HOSTS"),
        ({"gemini_api_key": None}, "GEMINI_API_KEY"),
        ({"database_url": "postgresql://postgres:postgres@127.0.0.1:54322/postgres"}, "DATABASE_URL"),
        ({"email_provider": "mailpit"}, "mailpit"),
        ({"turnstile_secret_key": "1x0000000000000000000000000000000AA"}, "TURNSTILE_SECRET_KEY"),
        ({"turnstile_secret_key": "2x0000000000000000000000000000000AA"}, "TURNSTILE_SECRET_KEY"),
        ({"turnstile_secret_key": " 3x0000000000000000000000000000000AA"}, "TURNSTILE_SECRET_KEY"),
        ({"database_url": "postgresql://postgres.abc:pw@aws-1-ap-northeast-2.pooler.supabase.com:6543/postgres?sslmode=require"}, "6543"),
        ({"database_url": "postgresql://postgres.abc:pw@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres"}, "sslmode"),
    ],
)
def test_unsafe_production_settings_fail_at_startup(change: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        Settings(_env_file=None, **{**SAFE_PRODUCTION, **change})  # type: ignore[call-arg]


def test_turnstile_testing_key_is_for_development_only() -> None:
    testing, real = "1x0000000000000000000000000000000AA", "0x4AAAAAAAexample"
    assert Settings(_env_file=None, environment="local", turnstile_secret_key=testing).turnstile_secret_key  # type: ignore[call-arg, arg-type]
    settings = Settings(_env_file=None, **{**SAFE_PRODUCTION, "turnstile_secret_key": real})  # type: ignore[call-arg]
    assert production_problems(settings) == []
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, **{**SAFE_PRODUCTION, "turnstile_secret_key": testing})  # type: ignore[call-arg]
    assert "0AA" not in str(refused.value) and "input_value" not in str(refused.value)  # the log never shows a piece of a key


def test_demo_email_is_allowed_in_production() -> None:
    """The safe default of the image: approved emails are shown in the app, never sent."""
    settings = Settings(_env_file=None, **{**SAFE_PRODUCTION, "email_provider": "demo", "resend_api_key": None})  # type: ignore[call-arg]
    assert production_problems(settings) == []


def test_local_settings_allow_development_values() -> None:
    settings = Settings(_env_file=None, environment="local", debug=True)  # type: ignore[call-arg]
    assert not settings.is_production


def test_production_app_hides_docs_and_dev_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real app module, imported with production settings."""
    import importlib
    import json
    import sys

    for key, value in SAFE_PRODUCTION.items():
        env = json.dumps(value) if isinstance(value, list) else str(value)
        monkeypatch.setenv(key.upper(), env)
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "")  # a developer's .env may hold Cloudflare's testing key
    get_settings.cache_clear()
    saved = sys.modules.pop("app.main", None)
    try:
        main = importlib.import_module("app.main")
        client = TestClient(main.app, base_url="http://api.example.com")
        for path in ("/docs", "/redoc", "/openapi.json", "/dev/llm/status"):
            assert client.get(path).status_code == 404, path
        assert not any(getattr(r, "path", "").startswith("/dev") for r in main.app.routes)
        wrong_host = TestClient(main.app, base_url="http://evil.example.net")
        assert wrong_host.get("/me").status_code == 400  # TrustedHostMiddleware
        # ...except the platform's startup probe: /health with whatever Host it sends.
        assert wrong_host.get("/health").status_code == 200
        assert client.get("/health").headers["Strict-Transport-Security"].startswith("max-age=")
    finally:
        sys.modules.pop("app.main", None)
        if saved is not None:
            sys.modules["app.main"] = saved
        get_settings.cache_clear()


# ---- /ready -------------------------------------------------------------------------------


def test_ready_reports_checks_without_details(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.health as health

    async def storage_down() -> str:
        raise ConnectionError("http://secret-host:5432 refused")

    monkeypatch.setattr(health, "_storage", storage_down)
    app = FastAPI()
    app.include_router(health.router)

    class Gateway:
        providers = {"gemini": object()}  # noqa: RUF012

    app.state.llm_gateway = Gateway()
    res = TestClient(app).get("/ready")
    assert res.status_code == 503
    assert res.json() == {"status": "not_ready", "checks": {"database": "fail", "storage": "fail", "llm": "ok"}}
    assert "secret-host" not in res.text
