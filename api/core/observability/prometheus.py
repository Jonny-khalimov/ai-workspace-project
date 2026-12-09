"""Prometheus metrics: numbers a monitoring server (Prometheus, Grafana Agent) scrapes every ~15 s.

GET /metrics returns plain text like:
    http_requests_total{method="POST",route="/chat",status="200"} 12
    llm_calls_total{provider="gemini",model="gemini-3.5-flash-lite",task="answer",status="ok"} 9

Counters only go up (Prometheus computes rates); histograms count observations per bucket, so
p50/p95 can be computed over any time window; gauges go up and down (active SSE streams).

Labels are kept low-cardinality on purpose: the route TEMPLATE (/documents/{document_id}), never
the real path, and never user ids, so the number of time series stays small.

Access: only with ENVIRONMENT=local, or with the X-Metrics-Token header equal to METRICS_TOKEN.
Anything else gets 404 (we don't even admit the endpoint exists).
"""

import hmac
import time
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings, get_settings

if TYPE_CHECKING:
    from core.observability.usage import UsageRecord

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds", "HTTP request duration (streams: until the last byte)", ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
LLM_CALLS = Counter("llm_calls_total", "LLM model attempts", ["provider", "model", "task", "status"])
LLM_LATENCY = Histogram(
    "llm_call_duration_seconds", "LLM model attempt duration", ["provider", "model"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60),
)
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["provider", "model", "direction"])
LLM_COST = Counter("llm_estimated_cost_usd_total", "Estimated cost on a paid tier (we use free tiers)",
                   ["provider", "model"])
ANSWER_CACHE = Counter("answer_cache_lookups_total", "Semantic answer cache lookups", ["result"])
SSE_ACTIVE = Gauge("sse_active_streams", "Server-Sent Event streams currently open")
USAGE_ROWS_DROPPED = Counter("llm_usage_rows_dropped_total", "llm_calls rows dropped (queue full / DB error)")


def observe_llm_call(row: "UsageRecord") -> None:
    LLM_CALLS.labels(row.provider, row.model, row.task, row.status).inc()
    LLM_LATENCY.labels(row.provider, row.model).observe(row.latency_ms / 1000)
    if row.tokens_in:
        LLM_TOKENS.labels(row.provider, row.model, "in").inc(row.tokens_in)
    if row.tokens_out:
        LLM_TOKENS.labels(row.provider, row.model, "out").inc(row.tokens_out)
    if row.estimated_cost_usd:
        LLM_COST.labels(row.provider, row.model).inc(row.estimated_cost_usd)


def observe_cache_lookup(hit: bool) -> None:
    ANSWER_CACHE.labels("hit" if hit else "miss").inc()


class MetricsMiddleware:
    """Counts every HTTP request by method, route template and status, and times it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope.get("method", "GET")
            HTTP_REQUESTS.labels(method, route, str(status_code)).inc()
            HTTP_LATENCY.labels(method, route).observe(time.perf_counter() - started)


router = APIRouter(tags=["monitoring"])


def metrics_allowed(settings: Settings, token: str | None) -> bool:
    if settings.environment == "local":
        return True
    expected = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
    return bool(expected and token and hmac.compare_digest(token.encode(), expected.encode()))


@router.get("/metrics", include_in_schema=False)
def metrics(
    settings: Annotated[Settings, Depends(get_settings)],
    x_metrics_token: Annotated[str | None, Header()] = None,
) -> Response:
    if not metrics_allowed(settings, x_metrics_token):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
