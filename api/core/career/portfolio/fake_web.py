"""A tiny fake internet for LLM_MODE=fake (CI, E2E) and the tests. Nothing here exists.

    github.com/sample-gildong          two repositories: "order-events" (strong), "todo-app" (weak, no README)
    https://portfolio.sample-dev.test  a small portfolio website with a sub-page, an external link
                                       that is dead, and a script that must never appear in the text
    http://internal.sample-dev.test    a name that points at a private address (SSRF test)
"""

import json
from datetime import UTC, datetime

import httpx

PUBLIC, PRIVATE = "93.184.216.34", "10.0.0.5"
SITE = "https://portfolio.sample-dev.test"

STRONG_README = """# order-events

주문 이벤트를 안정적으로 처리하는 백엔드 서비스입니다. 주문이 몰리면 API가 느려지는 문제를 해결하려고 만들었습니다.
이벤트를 Kafka에 먼저 저장하고 나중에 처리하여, 주문 응답 시간을 900ms에서 150ms로 줄였습니다.
by sample-gildong (홍길동, gildong@example.com)

![screenshot](docs/dashboard.png)

## 기술 스택
Python, FastAPI, Kafka, PostgreSQL, Docker

## 설치와 실행
```bash
docker compose up
```

## 데모
https://orders.sample-dev.test

## 설계
자세한 내용은 docs/architecture.md 를 보세요. 참고: https://dead.sample-dev.test/article
"""
STRONG_CODE = '''"""Consumes order events and stores them once."""

async def handle(event, db):
    # The event id is unique, so a repeated event changes nothing.
    await db.execute("insert into orders (event_id, body) values ($1, $2) on conflict do nothing", event.id, event.body)
'''
WEAK_CODE = "function add(item) { list.push(item); render(); }\n"

_REPO = {"fork": False, "archived": False, "size": 120, "default_branch": "main", "topics": []}
REPOS = {
    "order-events": {**_REPO, "name": "order-events", "full_name": "sample-gildong/order-events", "description": "Order event pipeline with FastAPI and Kafka",
                     "language": "Python", "stargazers_count": 4, "license": {"spdx_id": "MIT"}, "homepage": "https://orders.sample-dev.test", "pushed_at": "2026-11-20T00:00:00Z"},
    "todo-app": {**_REPO, "name": "todo-app", "full_name": "sample-gildong/todo-app", "description": None, "language": "JavaScript",
                 "stargazers_count": 0, "license": None, "homepage": "", "pushed_at": "2025-01-10T00:00:00Z"},
}  # fmt: skip
FORK = {**_REPO, "name": "big-framework", "full_name": "sample-gildong/big-framework", "fork": True, "stargazers_count": 9000}
TREES = {
    "order-events": [("README.md", 900), ("LICENSE", 1000), (".github/workflows/ci.yml", 400), ("docs/architecture.md", 2000), ("docs/dashboard.png", 9000),
                     ("app/consumer.py", 5000), ("app/main.py", 2000), ("app/models.py", 1500), ("tests/test_consumer.py", 1800), ("tests/test_main.py", 900)],
    "todo-app": [("index.html", 600), ("app.js", 700)],
}
FILES = {
    "order-events/main/README.md": STRONG_README, "order-events/main/app/consumer.py": STRONG_CODE,
    "order-events/main/app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n", "todo-app/main/app.js": WEAK_CODE,
}  # fmt: skip

SITE_HTML = """<!doctype html><html><head><title>견본 포트폴리오</title><style>p { color: red }</style>
<script>stealCookies("SCRIPT_TEXT_MUST_NOT_APPEAR")</script></head><body>
<h1>백엔드 개발자 홍길동</h1><p>이메일 gildong@example.com, 전화 010-1234-5678</p>
<p>주문과 결제처럼 실수하면 안 되는 서비스를 만듭니다. 문제를 먼저 측정하고, 작은 단위로 고치고, 결과를 숫자로 확인합니다.</p>
<h2>대표 프로젝트: 주문 이벤트 처리</h2><p>역할: 백엔드 설계와 개발 담당. Kafka와 Redis로 하루 30만 건을 처리했습니다.</p>
<a href="/projects/search">사내 문서 검색</a> <a href="https://dead.sample-dev.test/article">기술 블로그 글</a>
<a href="http://169.254.169.254/latest/meta-data">x</a>
</body></html>"""
SITE_PAGE_2 = """<html><head><title>사내 문서 검색</title></head><body><h1>사내 문서 검색 도구</h1>
<p>React와 FastAPI로 검색 화면을 만들어 문의를 월 200건에서 90건으로 줄였습니다.</p></body></html>"""


async def fake_resolver(host: str, port: int) -> list[str]:  # noqa: ARG001
    if host.startswith("internal.") or host == "localhost":
        return [PRIVATE]
    if host == "169.254.169.254":
        return [host]
    if host.startswith("dead."):
        raise OSError("no such host")
    return [PUBLIC]


def _commits() -> list[dict[str, object]]:
    day = datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z")
    by = ["sample-gildong"] * 34 + ["sample-teammate"] * 8
    return [{"author": {"login": a}, "commit": {"author": {"date": day}}} for a in by]


def fake_github(request: httpx.Request) -> httpx.Response:
    """api.github.com"""
    path = request.url.path
    if path == "/users/sample-gildong/repos":
        return httpx.Response(200, json=[FORK, REPOS["todo-app"], REPOS["order-events"]])
    for name, repo in REPOS.items():
        base = f"/repos/sample-gildong/{name}"
        if path == base:
            return httpx.Response(200, json=repo)
        if path == f"{base}/git/trees/main":
            return httpx.Response(200, json={"tree": [{"path": p, "type": "blob", "size": s} for p, s in TREES[name]]})
        if path == f"{base}/languages":
            return httpx.Response(200, json={"Python": 9000} if name == "order-events" else {"JavaScript": 700, "HTML": 600})
        if path == f"{base}/commits":
            return httpx.Response(200, json=_commits() if name == "order-events" else [])
    return httpx.Response(404, json={"message": "Not Found"})


def fake_web(request: httpx.Request) -> httpx.Response:
    """Everything else. The connection goes to an IP address, so the site is in the Host header."""
    host, path = request.headers["host"], request.url.path
    if host == "raw.githubusercontent.com" and (body := FILES.get(path.removeprefix("/sample-gildong/"))):
        return httpx.Response(200, text=body)
    if host == "portfolio.sample-dev.test" and path in ("/", "/projects/search"):
        return httpx.Response(200, html=SITE_HTML if path == "/" else SITE_PAGE_2)
    if host == "orders.sample-dev.test":
        return httpx.Response(200, html="<html><body>ok</body></html>")
    if host == "redirect.sample-dev.test":
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
    return httpx.Response(404, text=json.dumps({"error": "not found"}))
