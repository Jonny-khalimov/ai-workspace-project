"""LLM-as-judge: strict rubric, JSON output validated with pydantic.

ONE judge call per answered question returns three things:
  1. correctness  (0, 0.5 or 1) against the reference facts and the gold text,
  2. claims       every factual claim in the answer + whether the CITED sources support it
                  -> faithfulness = supported claims / all claims,
  3. citations    for each (sentence, [n]) pair we found: does source n support the sentence?
                  -> citation precision.
The judge should be a DIFFERENT model than the one that wrote the answer (models tend to rate
their own writing higher: self-preference bias). The runner picks the judge chain accordingly.
"""

from collections.abc import Sequence

from pydantic import BaseModel, Field

from core.llm.types import ChatMessage
from evals.metrics.answers import CitationPair, CitedSource

JUDGE_SYSTEM = """You are a strict evaluator of answers from a Korean company-document assistant.
You get: the QUESTION (maybe with chat history), REFERENCE facts and REFERENCE text (the gold
answer location), the ANSWER, the SOURCES the answer cited (numbered), and a list of CITATION
PAIRS (a sentence of the answer + one source number).

Return ONLY JSON with this shape:
{"correctness": 0 | 0.5 | 1, "correctness_reason": "...",
 "claims": [{"claim": "...", "supported": true|false}],
 "citations": [{"pair": <pair index>, "supported": true|false}]}

Rubric:
- correctness = 1: the answer states all reference facts correctly (any wording, any unit format:
  "100만 원" = "1,000,000원") and adds nothing that contradicts the reference.
  0.5: partly correct (some facts missing, or correct but mixed with a wrong detail).
  0: wrong, contradicts the reference, or refuses although the reference has the answer.
  If the reference says the documents do NOT contain the answer, a refusal is 1 and any invented
  answer is 0.
- claims: split the answer into atomic factual claims (numbers, dates, conditions, rules).
  "supported" = the claim is stated in the SOURCES text (not your own knowledge, not the
  reference). Greetings, "문서에서 찾을 수 없습니다" and pure restatements of the question are not
  claims. A claim mixing a supported and an unsupported part is NOT supported.
- citations: one entry per pair index given, in order. "supported" = that ONE source alone
  states what the sentence says (or the sentence's main fact).
Be strict and literal. Write reasons in English, at most 25 words."""


class JudgedClaim(BaseModel):
    claim: str = Field(max_length=500)
    supported: bool


class JudgedCitation(BaseModel):
    pair: int = Field(ge=0)
    supported: bool


class JudgeOutput(BaseModel):
    correctness: float = Field(ge=0, le=1)
    correctness_reason: str = Field(default="", max_length=600)
    claims: list[JudgedClaim] = Field(default_factory=list)
    citations: list[JudgedCitation] = Field(default_factory=list)


class JudgeScores(BaseModel):
    correctness: float
    faithfulness: float | None  # None = the answer makes no claims (e.g. a refusal)
    citation_supported: list[bool]  # aligned with the pairs sent
    reason: str
    unsupported_claims: list[str]


class JudgeOutputError(ValueError):
    """The judge returned JSON that does not fit the pairs we sent."""


def snap_correctness(value: float) -> float:
    """The rubric allows only 0 / 0.5 / 1: round anything else to the nearest of them."""
    return min((0.0, 0.5, 1.0), key=lambda allowed: abs(allowed - value))


def validate(output: JudgeOutput, n_pairs: int) -> JudgeScores:
    """Check the judge's output against what we asked and turn it into scores.
    Every pair must be judged exactly once; unknown pair indexes are an error."""
    seen: dict[int, bool] = {}
    for c in output.citations:
        if c.pair >= n_pairs:
            raise JudgeOutputError(f"pair index {c.pair} does not exist (only {n_pairs} pairs)")
        if c.pair in seen:
            raise JudgeOutputError(f"pair {c.pair} judged twice")
        seen[c.pair] = c.supported
    missing = [i for i in range(n_pairs) if i not in seen]
    if missing:
        raise JudgeOutputError(f"pairs not judged: {missing}")
    claims = output.claims
    return JudgeScores(
        correctness=snap_correctness(output.correctness),
        faithfulness=round(sum(c.supported for c in claims) / len(claims), 4) if claims else None,
        citation_supported=[seen[i] for i in range(n_pairs)],
        reason=output.correctness_reason,
        unsupported_claims=[c.claim for c in claims if not c.supported],
    )


def build_messages(
    *,
    question: str,
    history: Sequence[tuple[str, str]],
    reference_facts: Sequence[str],
    reference_text: str,
    answer: str,
    sources: Sequence[CitedSource],
    pairs: Sequence[CitationPair],
    judge_note: str = "",
    source_chars: int = 1200,
) -> list[ChatMessage]:
    """The judge prompt. Sources are the CITED chunks (what the answer claims to rely on)."""
    history_text = "\n".join(f"{role}: {text[:400]}" for role, text in history) or "(none)"
    facts = "\n".join(f"- {f.replace('|', ' / ')}" for f in reference_facts) or (
        "- (The documents do NOT contain the answer: the correct behaviour is to say so.)"
    )
    sources_text = "\n\n".join(
        f"[{s.n}] {s.document_title} > {' > '.join(s.heading_path[1:])}\n{s.content[:source_chars]}" for s in sources
    ) or "(the answer cites no sources)"
    pairs_text = "\n".join(f"{i}: [{p.n}] {p.sentence[:300]}" for i, p in enumerate(pairs)) or "(no pairs)"
    user = (
        f"CHAT HISTORY:\n{history_text}\n\nQUESTION:\n{question}\n\n"
        f"REFERENCE FACTS:\n{facts}\n\n"
        + (f"ALSO REQUIRED FOR correctness = 1:\n{judge_note}\n\n" if judge_note else "")
        + f"REFERENCE TEXT:\n{reference_text[:3000] or '(none)'}\n\n"
        f"ANSWER:\n{answer}\n\nSOURCES CITED BY THE ANSWER:\n{sources_text}\n\n"
        f"CITATION PAIRS (index: [source] sentence):\n{pairs_text}"
    )
    return [ChatMessage(role="system", content=JUDGE_SYSTEM), ChatMessage(role="user", content=user)]
