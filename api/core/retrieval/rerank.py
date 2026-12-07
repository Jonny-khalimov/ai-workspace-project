"""Stage 4 of search: LLM reranking (shared core).

ONE gateway call scores all candidates (0-10 + a very short reason). Retrieval finds
passages that LOOK similar; the reranker reads question and passage together and judges
whether the passage actually answers the question.

Token budget: Groq's free tier allows only 8K tokens per minute, so the "rerank" chain
starts with Gemini flash-lite (250K TPM). The prompt is still sized to fit the SMALLEST
model in the chain, so a fallback to Groq can always take the same prompt.
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from core.llm.chains import ModelRef
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage
from core.retrieval.fusion import Candidate
from core.tokens import estimate_tokens

logger = logging.getLogger(__name__)

OUTPUT_TOKENS_PER_CANDIDATE = 45  # {"id": 12, "score": 7, "reason": "~15 Korean syllables"}
OUTPUT_TOKENS_BASE = 50
BUDGET_SAFETY = 0.8  # our token estimate is rough: use at most 80% of a model's limit
MIN_SNIPPET_CHARS = 120  # below this a passage is too short to judge; drop candidates instead


class RerankItem(BaseModel):
    id: int
    score: float = Field(ge=0, le=10)
    reason: str = Field(default="", max_length=200)


class RerankOutput(BaseModel):
    results: list[RerankItem]


RERANK_SYSTEM = """You are a strict relevance judge for a Korean company-document search engine.
For EACH numbered passage, rate how well it answers the question:
  9-10 directly and fully answers it; 6-8 answers part of it; 3-5 same topic but does not answer;
  0-2 unrelated.
Judge only what is written in the passage. Return JSON: {"results": [{"id", "score", "reason"}]}
with one entry per passage. reason: at most 15 Korean words saying why."""


@dataclass
class RerankPlan:
    """What will be sent: the passages (maybe shortened or fewer) and the budget check."""

    candidates: list[Candidate]
    snippet_chars: int
    prompt_tokens: int
    max_output_tokens: int
    budget_tokens: int
    messages: list[ChatMessage] = field(default_factory=list)

    @property
    def fits(self) -> bool:
        return self.prompt_tokens + self.max_output_tokens <= self.budget_tokens


@dataclass(frozen=True)
class RerankOutcome:
    ok: bool
    model: str | None = None
    error: str | None = None
    scored: int = 0
    prompt_tokens: int = 0
    budget_tokens: int = 0
    snippet_chars: int = 0
    sent: int = 0


def snippet(candidate: Candidate, max_chars: int) -> str:
    """Heading path + start of the content, at most `max_chars` characters."""
    head = " > ".join(candidate.heading_path)
    text = f"[{head}] {' '.join(candidate.content.split())}" if head else " ".join(candidate.content.split())
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"


def build_messages(query: str, candidates: Sequence[Candidate], snippet_chars: int) -> list[ChatMessage]:
    passages = "\n".join(f"[{i}] {snippet(c, snippet_chars)}" for i, c in enumerate(candidates, start=1))
    return [
        ChatMessage(role="system", content=RERANK_SYSTEM),
        ChatMessage(role="user", content=f"Question: {query}\n\nPassages:\n{passages}"),
    ]


def token_budget(chain: Sequence[ModelRef]) -> int:
    """Prompt + output tokens one rerank call may use: 80% of the smallest limit (context
    window or tokens-per-minute) of any model in the chain, so every fallback fits."""
    limits = [
        min(x for x in (ref.spec.max_context_tokens, ref.spec.tokens_per_minute) if x)
        for ref in chain
    ]
    return int(min(limits) * BUDGET_SAFETY) if limits else 0


def plan_rerank(query: str, candidates: Sequence[Candidate], snippet_chars: int, budget: int) -> RerankPlan:
    """Fit the prompt into `budget`: first shorten every passage, then drop the lowest-ranked."""
    chosen = list(candidates)
    chars = snippet_chars
    while True:
        messages = build_messages(query, chosen, chars)
        plan = RerankPlan(
            candidates=chosen,
            snippet_chars=chars,
            prompt_tokens=sum(estimate_tokens(m.content) for m in messages),
            max_output_tokens=OUTPUT_TOKENS_BASE + OUTPUT_TOKENS_PER_CANDIDATE * len(chosen),
            budget_tokens=budget,
            messages=messages,
        )
        if plan.fits or not chosen:
            return plan
        if chars > MIN_SNIPPET_CHARS:
            chars = max(MIN_SNIPPET_CHARS, int(chars * 0.75))
        else:
            chosen = chosen[:-1]


async def rerank(
    query: str,
    candidates: list[Candidate],
    gateway: LLMGateway,
    *,
    snippet_chars: int,
    timeout_s: float,
) -> RerankOutcome:
    """Fill `rerank` / `rerank_reason` on the candidates. Never raises: on failure the caller
    keeps the fused order (graceful degradation)."""
    if not candidates:
        return RerankOutcome(ok=False, error="no candidates")
    budget = token_budget(gateway.chains["rerank"])
    plan = plan_rerank(query, candidates, snippet_chars, budget)
    info = {"prompt_tokens": plan.prompt_tokens, "budget_tokens": budget,
            "snippet_chars": plan.snippet_chars, "sent": len(plan.candidates)}
    if not plan.candidates or not plan.fits:
        return RerankOutcome(ok=False, error="prompt does not fit the token budget", **info)
    try:
        async with asyncio.timeout(timeout_s):
            result = await gateway.generate_json(
                plan.messages, RerankOutput, task="rerank", temperature=0.0, max_tokens=plan.max_output_tokens
            )
    except (LLMError, TimeoutError) as err:
        error = f"{type(err).__name__}: {str(err)[:200]}" if str(err) else type(err).__name__
        logger.warning("search_rerank_failed keeping the fused order (%s)", error)
        return RerankOutcome(ok=False, error=error, **info)

    scored = 0
    for item in result.data.results:
        if 1 <= item.id <= len(plan.candidates):  # ignore ids the model made up
            target = plan.candidates[item.id - 1]
            if target.rerank is None:
                target.rerank = round(item.score, 1)
                target.rerank_reason = item.reason.strip()[:120]
                scored += 1
    if scored == 0:
        return RerankOutcome(ok=False, error="the model scored no passage", model=result.response.model, **info)
    return RerankOutcome(ok=True, model=result.response.model, scored=scored, **info)


def rerank_order(candidates: Sequence[Candidate]) -> list[Candidate]:
    """Rerank score first, RRF score as the tie-breaker. Unscored chunks go last."""
    return sorted(candidates, key=lambda c: (c.rerank is None, -(c.rerank or 0.0), -c.rrf))
