"""Reads a portfolio: GitHub (public API), public web pages (safe_fetch), PDF (pages as pictures).

Owner names, emails and phone numbers are removed from every text HERE, so the rubric step cannot
know whose work it is. Followers and avatars are never requested.
"""

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
import pymupdf

from core.career.portfolio.schemas import Coverage, Material, Signal
from core.career.portfolio.signals import CI, NOISE, README, SOURCE, TEST, demo_link, readme_links, repo_signals
from core.career.privacy import mask_text
from core.career.reading import drop_injections
from core.career.schemas import Evidence, Line, Text
from core.career.skills import find_skills
from core.ingestion.errors import FileLimitError, ParseError
from core.security.guard import GuardScanner
from core.security.safe_fetch import Page, Reason, SafeFetcher, SafeFetchError

logger = logging.getLogger(__name__)

API = "https://api.github.com"
README_CHARS, CODE_CHARS, SITE_CHARS = 4000, 1200, 4000
CODE_FILES = 2
MIN_SITE_CHARS = 200  # less text: probably a page that needs JavaScript
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

REASONS: dict[Reason | Literal["rate_limited", "private", "empty", "limit", "injection"], Text] = {
    "blocked": Text(ko="허용되지 않는 주소입니다 (공개된 http/https 주소만 읽습니다).", en="This address is not allowed (only public http/https addresses are read)."),
    "not_found": Text(ko="페이지가 없습니다 (404).", en="The page does not exist (404)."),
    "unreachable": Text(ko="사이트에 연결할 수 없습니다.", en="The site could not be reached."),
    "timeout": Text(ko="사이트의 응답이 너무 느립니다.", en="The site was too slow."),
    "too_large": Text(ko="페이지가 너무 큽니다.", en="The page is too large."),
    "not_text": Text(ko="글이 있는 웹 페이지가 아닙니다.", en="This is not a web page with text."),
    "refused": Text(ko="사이트가 접근을 거부했습니다.", en="The site refused access."),
    "rate_limited": Text(ko="GitHub의 무료 요청 한도에 도달했습니다. 나중에 다시 시도하세요.", en="GitHub's free request limit was reached. Please try again later."),
    "private": Text(ko="저장소가 없거나 비공개입니다.", en="The repository does not exist or is private."),
    "empty": Text(ko="읽을 수 있는 글이 거의 없습니다 (JavaScript가 필요한 페이지일 수 있습니다).", en="There is almost no readable text (the page may need JavaScript)."),
    "limit": Text(ko="한 번에 검토하는 개수를 넘었습니다.", en="More than we review at once."),
    "injection": Text(ko="AI에게 지시하는 문장이 있어 그 부분을 빼고 읽었습니다.", en="It contained instructions for the AI. We left that part out."),
}  # fmt: skip


@dataclass(frozen=True)
class PortfolioLimits:
    repos: int = 3
    sites: int = 2
    site_pages: int = 3
    pdf_pages: int = 8
    links: int = 5  # how many README links are checked


@dataclass
class Collected:
    materials: list[Material] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)


class RepoError(Exception):
    def __init__(self, reason: Literal["rate_limited", "private", "unreachable"]) -> None:
        super().__init__(reason)
        self.reason = reason


class GitHub:
    """Read-only calls to the public API. Without a token: 60 requests per hour."""

    def __init__(self, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "portfolio-reader"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.AsyncClient(headers=headers, timeout=10.0, transport=transport, follow_redirects=False)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(self, path: str, **params: str | int) -> Any:
        try:
            response = await self._client.get(API + path, params=params)
            if response.status_code in (301, 307) and response.headers.get("location", "").startswith(API + "/"):
                response = await self._client.get(response.headers["location"])  # a renamed repository
        except httpx.HTTPError as exc:
            raise RepoError("unreachable") from exc
        if response.status_code == 429 or (response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"):
            raise RepoError("rate_limited")
        if response.status_code == 409:  # an empty repository has no commits and no tree
            return None
        if response.status_code in (401, 403, 404, 451):
            raise RepoError("private")
        if response.status_code >= 400:
            raise RepoError("unreachable")
        try:
            return response.json()
        except ValueError as exc:
            raise RepoError("unreachable") from exc


def github_target(url: str) -> tuple[str, str | None] | None:
    """(owner, repo or None) for a github.com address."""
    parts = urlsplit(url if "://" in url else f"https://{url}")
    if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
        return None
    names = [unquote(p) for p in parts.path.split("/") if p]
    if not names or not all(_NAME.match(n) for n in names[:2]) or names[0] in ("orgs", "topics", "search", "settings", "features"):
        return None
    return names[0], names[1].removesuffix(".git") if len(names) > 1 else None


def _relevance(repo: dict[str, Any], wanted: frozenset[str]) -> tuple[int, str]:
    text = " ".join([str(repo.get("name") or "").replace("-", " "), str(repo.get("description") or ""), str(repo.get("language") or ""), *(repo.get("topics") or [])])
    return len(find_skills(text) & wanted), str(repo.get("pushed_at") or "")


class PortfolioReader:
    def __init__(self, github: GitHub, fetcher: SafeFetcher, scanner: GuardScanner | None, limits: PortfolioLimits) -> None:
        self.github, self.fetcher, self.scanner, self.limits = github, fetcher, scanner, limits

    async def read(self, links: Sequence[str], wanted: frozenset[str], *, name: str | None = None, blind: bool = False) -> Collected:
        """`wanted`: skills of the posting, to pick the repositories that matter for this job."""
        result = Collected()
        urls = list(dict.fromkeys(link.strip() for link in links if link.strip()))
        targets = [(u, github_target(u)) for u in urls]
        await self._repos([t for _, t in targets if t], wanted, result, name)
        sites = [u for u, t in targets if t is None]
        for n, url in enumerate(sites, start=1):
            label = f"Link {n}" if blind else url[:120]
            if n > self.limits.sites:
                result.coverage.append(Coverage(label=label, status="skipped", reason=REASONS["limit"]))
            else:
                await self._site(f"site{n}", url, label, result, name)
        if blind:
            for m in result.materials:
                m.url = None
        return result

    # --- shared ---

    async def _clean(self, id_: str, texts: dict[str, str], title: str, names: Sequence[str], coverage: list[Coverage]) -> dict[str, str]:
        """Personal data and owner names out, then the injection guard, line by line."""
        lines: list[Line] = []
        origin: list[str] = []
        for ref, text in texts.items():
            for name in names:
                text = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", "[OWNER]", text)
            for raw in mask_text(text, name=names[-1] if len(names) > 1 else None, blind=True).splitlines():
                if raw.strip():
                    lines.append(Line(n=len(lines) + 1, text=raw[:600]))
                    origin.append(ref)
        kept, dropped = await drop_injections(self.scanner, lines)
        if dropped:
            coverage.append(Coverage(label=title, status="partial", reason=REASONS["injection"]))
        result: dict[str, list[str]] = {}
        for line in kept:
            result.setdefault(origin[line.n - 1], []).append(line.text)
        return {ref: "\n".join(body) for ref, body in result.items()}

    # --- GitHub ---

    async def _repos(self, targets: list[tuple[str, str | None]], wanted: frozenset[str], result: Collected, name: str | None) -> None:
        chosen: dict[str, dict[str, Any]] = {}
        for owner, repo in targets[:6]:
            try:
                if repo:
                    found = await self.github.get(f"/repos/{quote(owner)}/{quote(repo)}")
                    chosen.setdefault(f"{owner}/{repo}".lower(), found)
                    continue
                listed = await self.github.get(f"/users/{quote(owner)}/repos", per_page=100, sort="pushed", type="owner") or []
            except RepoError as exc:
                result.coverage.append(Coverage(label=repo or "GitHub", status="skipped", reason=REASONS[exc.reason]))
                continue
            own = [r for r in listed if not r.get("fork") and not r.get("archived") and r.get("size", 1)]
            own.sort(key=lambda r: _relevance(r, wanted), reverse=True)
            for r in own:
                chosen.setdefault(str(r.get("full_name", "")).lower(), r)
        repos = list(chosen.values())
        for n, repo in enumerate(repos[: self.limits.repos], start=1):
            title = str(repo.get("name") or f"repo{n}")[:100]
            try:
                result.materials.append(await self._repo(f"repo{n}", repo, title, name, result.coverage))
                result.coverage.append(Coverage(label=title, status="read", reason=Text(
                    ko="README, 파일 목록, 커밋 기록과 일부 코드를 읽었습니다.", en="Read the README, the list of files, the commit history and some code.")))
            except RepoError as exc:
                result.coverage.append(Coverage(label=title, status="skipped", reason=REASONS[exc.reason]))
        if len(repos) > self.limits.repos:
            more = len(repos) - self.limits.repos
            result.coverage.append(Coverage(label=f"GitHub (+{more})", status="skipped", reason=REASONS["limit"]))

    async def _repo(self, id_: str, repo: dict[str, Any], title: str, name: str | None, coverage: list[Coverage]) -> Material:
        full = str(repo["full_name"])
        owner = full.split("/")[0]
        branch = str(repo.get("default_branch") or "main")
        base = f"/repos/{quote(full)}"
        since = (datetime.now(UTC) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
        tree, languages, commits = await asyncio.gather(
            self.github.get(f"{base}/git/trees/{quote(branch, safe='')}", recursive=1),
            self.github.get(f"{base}/languages"),
            self.github.get(f"{base}/commits", since=since, per_page=100),
        )
        paths = [str(t["path"]) for t in (tree or {}).get("tree", []) if t.get("type") == "blob"][:5000]
        readme_path = next((p for p in paths if README.match(p)), None)
        raw = f"https://raw.githubusercontent.com/{quote(full)}/{quote(branch)}/"
        readme = await self._file(raw + quote(readme_path), README_CHARS * 3) if readme_path else ""

        # The biggest source files say most about the code. Sizes come with the tree.
        sizes = {str(t["path"]): int(t.get("size") or 0) for t in (tree or {}).get("tree", [])}
        code = [p for p in paths if SOURCE.search(p) and not NOISE.search(p)]
        picked = sorted((p for p in code if not TEST.search(p) and sizes[p] < 100_000), key=lambda p: -sizes[p])[:CODE_FILES]
        texts = {f"{id_}:{readme_path}": readme[:README_CHARS]} if readme.strip() else {}
        for path, body in zip(picked, await asyncio.gather(*(self._file(raw + quote(p), 100_000) for p in picked)), strict=True):
            if body.strip():
                texts[f"{id_}:{path}"] = body[:CODE_CHARS]
        if repo.get("description"):
            texts[f"{id_}:description"] = str(repo["description"])[:300]

        demo = demo_link(readme, str(repo.get("homepage") or ""))
        links = [u for u in readme_links(readme, self.limits.links) if u != demo]
        demo_works, *opened = await asyncio.gather(self._works(demo), *(self._works(u) for u in links))
        authors = [((c.get("author") or {}).get("login") or "").lower() for c in commits or []]
        share = sum(a == owner.lower() for a in authors) / len(authors) if authors else None
        signals = repo_signals(
            id_, paths, readme_path, readme, has_license=bool(repo.get("license")), commits=len(commits or []), owner_share=share,
            demo=demo, demo_works=demo_works, broken=[u for u, ok in zip(links, opened, strict=True) if ok is False], checked=len(links))
        cleaned = await self._clean(id_, texts, title, [owner, name] if name else [owner], coverage)
        cleaned[f"{id_}:files"] = "\n".join(p for p in paths if not NOISE.search(p) or CI.search(p))[:2000]
        return Material(id=id_, kind="repo", title=title, url=f"https://github.com/{full}", languages=list(languages or {})[:6],
                        stars=int(repo.get("stargazers_count") or 0), files=len(code), owner_share=share, signals=signals, texts=cleaned)

    async def _file(self, url: str, limit: int) -> str:
        try:
            return (await self.fetcher.get_text(url)).text[:limit]
        except SafeFetchError:
            return ""

    async def _works(self, url: str | None) -> bool | None:
        return await self.fetcher.works(url) if url else None

    # --- web pages ---

    async def _site(self, id_: str, url: str, label: str, result: Collected, name: str | None) -> None:
        url = url if "://" in url else f"https://{url}"
        try:
            first = await self.fetcher.get_text(url)
        except SafeFetchError as exc:
            result.coverage.append(Coverage(label=label, status="skipped", reason=REASONS[exc.reason]))
            return
        pages = [(first, read_html(first))]
        host = urlsplit(first.url).hostname
        inside = [u for u in dict.fromkeys(urljoin(first.url, h).split("#")[0] for h in pages[0][1].links)
                  if urlsplit(u).hostname == host and u.rstrip("/") != first.url.rstrip("/")]
        wanted = sorted(inside, key=lambda u: not re.search(r"project|work|portfolio|case|프로젝트", unquote(u), re.I))
        for more in wanted[: self.limits.site_pages - 1]:
            try:
                page = await self.fetcher.get_text(more)
                pages.append((page, read_html(page)))
            except SafeFetchError:
                continue
        texts = {f"{id_}:page{n}": p.text[:SITE_CHARS] for n, (_, p) in enumerate(pages, start=1) if p.text.strip()}
        if sum(map(len, texts.values())) < MIN_SITE_CHARS:
            result.coverage.append(Coverage(label=label, status="skipped", reason=REASONS["empty"]))
            return
        title = pages[0][1].title[:100] or label
        outside = [u for u in dict.fromkeys(urljoin(first.url, h) for h in pages[0][1].links) if u.startswith("http") and urlsplit(u).hostname != host]
        opened = await asyncio.gather(*(self._works(u) for u in outside[: self.limits.links]))
        broken = [u for u, ok in zip(outside, opened, strict=False) if ok is False]
        signals = [Signal(id="text", status="good", note=Text(ko=f"페이지 {len(pages)}개를 읽었습니다.", en=f"Read {len(pages)} page(s)."),
                          evidence=[Evidence(ref=ref, quote=title) for ref in list(texts)[:2]])]
        if opened:
            signals.append(Signal(id="links", status="partial" if broken else "good", note=Text(
                ko=f"링크 {len(opened)}개 중 {len(broken)}개가 열리지 않습니다.", en=f"{len(broken)} of {len(opened)} links do not open.")))
        cleaned = await self._clean(id_, texts, title, [name, name] if name else [], result.coverage)
        title = mask_text(title, name=name, blind=True) or label
        result.materials.append(Material(id=id_, kind="site", title=title, url=first.url, signals=signals, texts=cleaned))
        skipped = len(inside) - (len(pages) - 1)
        result.coverage.append(Coverage(label=label, status="partial" if skipped > 0 else "read", reason=REASONS["limit"] if skipped > 0 else Text(
            ko="공개된 글을 읽었습니다.", en="Read the public text.")))


# --- HTML -> text (standard library: no browser, no scripts) -------------------------------------------


class _Reader(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "iframe", "object"})
    BREAKS = frozenset({"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "header", "footer"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        if tag in self.BREAKS:
            self.parts.append("\n")
        href = dict(attrs).get("href")
        if tag == "a" and href and len(self.links) < 200:
            self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)

    @property
    def text(self) -> str:
        lines = (re.sub(r"\s+", " ", x).strip() for x in "".join(self.parts).split("\n"))
        return "\n".join(x for x in lines if x)


def read_html(page: Page) -> _Reader:
    reader = _Reader()
    if page.content_type.startswith("text/html") or page.content_type.endswith("xhtml+xml"):
        reader.feed(page.text)
        reader.title = re.sub(r"\s+", " ", reader.title).strip()
    else:
        reader.parts.append(page.text)
    return reader


# --- PDF portfolio (runs in the isolated parser process) --------------------------------------------------

_PRIVATE = re.compile(r"[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)0\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)|(?<!\d)\d{6}\s*-\s*\d{7}(?!\d)")


def render_pdf(data: bytes, max_pages: int, name: str | None) -> tuple[int, list[bytes], list[str]]:
    """(number of pages, the first pages as JPEG, their text). Emails, phone numbers and the name are
    painted over BEFORE a page becomes a picture. Text inside a photo cannot be found this way."""
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ParseError("This PDF is protected with a password.")
            total = doc.page_count
            if total > 200:
                raise FileLimitError("This PDF has too many pages.")
            images, texts = [], []
            for page in doc.pages(0, min(total, max_pages)):
                text = page.get_text()
                private = {m.group(0) for m in _PRIVATE.finditer(text)} | ({name} if name and name in text else set())
                for value in private:
                    for rect in page.search_for(value):
                        page.add_redact_annot(rect, fill=(0.6, 0.6, 0.6))
                if private:
                    page.apply_redactions()
                zoom = min(2.0, 1100 / max(page.rect.width, page.rect.height, 1))
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                images.append(bytes(pixmap.tobytes("jpeg", jpg_quality=80)))
                texts.append(page.get_text()[:3000])
            return total, images, texts
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
        raise ParseError("This PDF is damaged and could not be opened.") from exc


def pdf_material(total: int, images: list[bytes], texts: list[str], name: str | None) -> tuple[Material, Coverage]:
    shown = len(images)
    material = Material(
        id="pdf1", kind="pdf", title="PDF 포트폴리오", images=images,
        texts={f"pdf1:p{n}": mask_text(t, name=name, blind=True) for n, t in enumerate(texts, start=1)},
        signals=[Signal(id="pages", status="good", note=Text(ko=f"{total}쪽 중 {shown}쪽을 보았습니다.", en=f"Looked at {shown} of {total} pages."),
                        evidence=[Evidence(ref="pdf1:p1", quote="p. 1", page=1)])])
    return material, Coverage(label="PDF", status="partial" if total > shown else "read", reason=material.signals[0].note)
