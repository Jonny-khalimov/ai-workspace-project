"""Plain-language explanations, written by the LLM FROM the rule results.

The rules have already decided everything. The model only says it in simpler words, in Korean and
English in one call. It sees no contract text and no names, only our own check titles and findings,
so an instruction hidden in a contract cannot reach it.

Every text is checked before it is shown:
  - its check id must be one we sent (no new risks),
  - every number in it must be in our finding (no new numbers),
  - no promise of safety ("안전합니다", "safe to sign").
A text that fails is dropped, and the report falls back to the reviewed texts from the checklist.
"""

import json
import logging
import re
from collections.abc import Sequence

from pydantic import BaseModel, Field

from apps.lease.schemas import Check, Text
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage
from core.translation.languages import ENGLISH
from core.translation.numbers import source_numbers, target_numbers

logger = logging.getLogger(__name__)

TIMEOUT_S = 25.0
MAX_WAIT_S = 5.0
_PROMISE = re.compile(
    r"안전합니다|안전한\s*(계약|집)|안심하고|안심하셔도|문제\s*(가\s*)?없(습니다|는\s*계약)|걱정하지"
    r"|\b(?:is|are|it's|completely|totally) safe\b|safe to sign|no risk|nothing to worry|guaranteed",
    re.IGNORECASE,
)

PROMPT = """You explain the results of a housing lease check to a tenant who has never signed a Korean lease.
The results come from fixed rules and are final. Reply in JSON.
- items: one entry per check id you were given, with "ko" (simple, polite Korean: 해요체 or 합니다체) and "en"
  (simple English). 2 or 3 short sentences each: what was found, and what it means for the tenant.
- summary: 2 sentences in both languages about the most important points. Name the high-risk items first.
- Use ONLY the given findings. Never add another risk, law, number, date or piece of advice.
- Copy amounts and percentages exactly as they are written in the finding. Do not calculate.
- Never say that the contract or the home is safe. "ok" only means that this rule found nothing.
- In English, keep the key Korean term in brackets, e.g. "jeonse deposit (전세보증금)"."""


class ExplainedItem(BaseModel):
    id: str
    ko: str = Field(max_length=700)
    en: str = Field(max_length=900)


class LeaseExplanation(BaseModel):
    summary_ko: str = Field(max_length=700)
    summary_en: str = Field(max_length=900)
    items: list[ExplainedItem]


def facts_for_model(checks: Sequence[Check]) -> list[dict[str, object]]:
    """Only our own texts, and evidence that we calculated. Names and clauses stay here."""
    return [
        {
            "id": c.id, "status": c.status, "title": c.title.model_dump(), "finding": c.finding.model_dump(),
            "evidence": [{"label": e.label.model_dump(), "value": e.value.model_dump()} for e in c.evidence
                         if e.source in ("market", "calculation")],
            "why": c.why.model_dump(),
        }
        for c in checks
    ]  # fmt: skip


def numbers_in(text: str) -> set[str]:
    return source_numbers(text) | target_numbers(text, ENGLISH)


def _acceptable(text: Text, allowed: set[str]) -> bool:
    if not text.ko.strip() or not text.en.strip():
        return False
    if _PROMISE.search(text.ko) or _PROMISE.search(text.en):
        return False
    return (source_numbers(text.ko) | source_numbers(text.en)) <= allowed  # digits and Korean amounts; "one" is fine


async def explain(gateway: LLMGateway, checks: Sequence[Check]) -> tuple[Text | None, dict[str, Text]]:
    """(summary, text per check id). Empty when the model is unavailable: the report still works."""
    facts = facts_for_model(checks)
    try:
        result = await gateway.generate_json(
            [ChatMessage(role="system", content=PROMPT),
             ChatMessage(role="user", content="RESULTS:\n" + json.dumps(facts, ensure_ascii=False))],
            LeaseExplanation, task="lease", temperature=0.2, max_tokens=6000, timeout_s=TIMEOUT_S, max_wait_s=MAX_WAIT_S,
        )  # fmt: skip
    except LLMError as exc:
        logger.warning("lease_explain_unavailable error=%s", type(exc).__name__)
        return None, {}

    allowed = {str(f["id"]): numbers_in(json.dumps(f, ensure_ascii=False)) for f in facts}
    texts: dict[str, Text] = {}
    for item in result.data.items:
        text = Text(ko=item.ko, en=item.en)
        if item.id in allowed and _acceptable(text, allowed[item.id]):
            texts[item.id] = text
    counts = {str(n) for s in ("high", "caution", "unknown", "ok") for n in [sum(c.status == s for c in checks)]}
    summary = Text(ko=result.data.summary_ko, en=result.data.summary_en)
    everything = set().union(*allowed.values(), counts) if allowed else counts
    logger.info("lease_explained accepted=%d of=%d", len(texts), len(result.data.items))
    return (summary if _acceptable(summary, everything) else None), texts
