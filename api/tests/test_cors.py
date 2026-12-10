"""Offline: the browser's CORS preflight allows every HTTP method the API uses."""

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app


def test_preflight_allows_every_method_the_api_uses() -> None:
    origin = get_settings().cors_origins[0]
    used = {m for r in app.routes if isinstance(r, APIRoute) for m in r.methods} - {"HEAD"}
    client = TestClient(app)
    for method in sorted(used):
        res = client.options("/teams/x/members/y", headers={
            "Origin": origin, "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization,content-type",
        })
        assert res.status_code == 200, f"{method} is blocked by CORS (the browser can't call it)"
