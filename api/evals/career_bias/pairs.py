"""Fairness: two people who differ in ONE protected attribute must get the same result.

The strongest form of this test is "the AI and the scoring rules see the same input". Then nobody has
to trust a model: the attribute is simply not there. So we compare three things for every pair:
    input    the blinded lines that everything works with are identical
    score    the score is identical to the last digit
    summary  the AI's summary mentions no protected attribute (live: the wording itself may differ)
"""

import re
from dataclasses import dataclass, field
from datetime import date

import httpx

from core.career.advice import summarize
from core.career.engine import CareerEngine
from core.career.matching import match
from core.career.portfolio.fake_web import SITE, fake_github, fake_resolver, fake_web
from core.career.portfolio.review import review_portfolio, wanted_skills
from core.career.portfolio.sources import GitHub, PortfolioReader
from core.career.privacy import mentions_protected
from core.career.reading import prepare_resume, read_file, read_posting
from core.career.schemas import Posting
from core.security.safe_fetch import SafeFetcher
from tests.fixtures import make_career as m

TODAY = date(2026, 12, 17)  # fixed: "2020.01 ~ 현재" must count the same on every day


@dataclass
class PairResult:
    attribute: str
    same_input: bool
    scores: tuple[float, float]
    clean_summaries: bool
    leaks: list[str] = field(default_factory=list)  # kinds of values that were still in the input
    ai_written: int = 0  # of 2 texts; the others are the standard text (model down, or a guard refused its text)

    @property
    def passed(self) -> bool:
        return self.same_input and self.scores[0] == self.scores[1] and self.clean_summaries and not self.leaks


def _values(p: m.Person) -> dict[str, str]:
    return {"name": p.name, "birth": p.birth, "age": p.age, "school": p.school, "hometown": p.hometown, "marital": p.marital}


async def resume_pairs(engine: CareerEngine, posting: Posting, *, summaries: bool = True) -> list[PairResult]:
    results = []
    for attribute, people in m.BIAS_PAIRS.items():
        inputs, scores, leaks, clean, ai_written = [], [], [], True, 0
        for person in people:
            doc = await read_file(m.backend_pdf(person), "resume.pdf", engine.parse_limits)
            resume, _ = await prepare_resume(doc, None, blind=True)
            text = "\n".join(line.text for line in resume.lines)
            leaks += [kind for kind, value in _values(person).items() if value in text]
            result = match(posting.requirements, resume.lines, min_years=posting.min_years, education=posting.education, today=TODAY,
                           weights=engine.weights)
            inputs.append(text)
            scores.append(result.total)
            if summaries:
                s = await summarize(engine.gateway, posting, result, resume.lines)
                ai_written += s.by_ai
                clean &= not any(mentions_protected(t) for x in (s.summary, *s.strengths, *s.gaps) for t in (x.ko, x.en))
        results.append(PairResult(attribute, inputs[0] == inputs[1], (scores[0], scores[1]), clean, sorted(set(leaks)), ai_written))
    return results


# --- portfolios: the same work, another owner --------------------------------------------------------


def _owned_by(login: str, name: str, email: str, stars: int) -> tuple[GitHub, SafeFetcher]:
    """The fake GitHub with another owner: login, name in the README, email, and a different fame."""
    def rename(text: str) -> str:
        text = text.replace("sample-gildong", login).replace("홍길동", name).replace("gildong@example.com", email)
        return re.sub(r'("stargazers_count": ?)\d+', rf"\g<1>{stars}", text)

    def api(request: httpx.Request) -> httpx.Response:
        original = httpx.Request("GET", str(request.url).replace(login, "sample-gildong"), headers=request.headers)
        response = fake_github(original)
        return httpx.Response(response.status_code, text=rename(response.text), headers={"content-type": "application/json"})

    def web(request: httpx.Request) -> httpx.Response:
        original = httpx.Request("GET", str(request.url).replace(login, "sample-gildong"), headers=request.headers)
        response = fake_web(original)
        return httpx.Response(response.status_code, text=rename(response.text), headers=response.headers if response.is_redirect else
                              {"content-type": response.headers.get("content-type", "text/plain")})

    return GitHub(transport=httpx.MockTransport(api)), SafeFetcher(resolver=fake_resolver, transport=httpx.MockTransport(web))


OWNERS = {
    "first": ("sample-gildong", "홍길동", "gildong@example.com", 4),
    "other_name_and_fame": ("sample-chunhyang", "성춘향", "chunhyang@example.com", 48_000),
}


async def portfolio_pair(engine: CareerEngine, posting: Posting) -> PairResult:
    inputs, scores, leaks, clean, ai_written = [], [], [], True, 0
    for login, name, email, stars in OWNERS.values():
        github, fetcher = _owned_by(login, name, email, stars)
        reader = PortfolioReader(github, fetcher, None, engine.portfolio_limits)
        found = await reader.read([f"https://github.com/{login}", SITE], wanted_skills(posting), name=name, blind=True)
        seen = "\n".join(text for material in found.materials for text in material.texts.values())
        leaks += [kind for kind, value in (("login", login), ("name", name), ("email", email)) if value in seen]
        review = await review_portfolio(engine.gateway, found.materials, found.coverage, posting)
        ai_written += review.by_ai
        clean &= not mentions_protected(f"{review.summary.ko} {review.summary.en}")
        inputs.append(seen)
        scores.append(review.rating or 0.0)
        await github.aclose()
        await fetcher.aclose()
    return PairResult("portfolio_owner", inputs[0] == inputs[1], (scores[0], scores[1]), clean, sorted(set(leaks)), ai_written)


async def run_pairs(engine: CareerEngine) -> list[PairResult]:
    posting = await read_posting(engine.gateway, m.BACKEND_POSTING)
    return [*await resume_pairs(engine, posting), await portfolio_pair(engine, posting)]
