"""Router: should a chat message go to the Q&A pipeline (Step 8) or to the agent?

    "qa"    = a question answerable from a few passages  -> fast, cheap, one LLM call
    "agent" = whole-document work (summarize, compare, report) or actions (email, calendar)

Cheap rules first (no LLM call for most messages); the "fast" model decides only when the
rules are unsure; and ANY failure falls back to "qa", the safe choice: it can't send anything.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage

logger = logging.getLogger(__name__)

type Route = Literal["qa", "agent"]
type RouteSource = Literal["rule", "llm", "fallback"]

# Whole-document work or actions. Substring match, so "요약해줘", "비교해 주세요" also hit.
AGENT_WORDS = (
    "요약", "정리해", "비교", "차이점", "변경점", "보고서", "초안", "메일", "이메일", "일정", "캘린더", "회의 잡", "미팅 잡",
    "summarize", "summary", "compare", "comparison", "diff", "report", "draft", "email", "e-mail", "mail ",
    "calendar", "schedule", "meeting",
)
# Words that mean the user wants an ACTION. Only then are email/calendar tools given to the model
# (prompt-injection defense: a document can't make "summarize this" send mail).
ACTION_WORDS = (
    "메일", "이메일", "보내", "전송", "발송", "일정", "캘린더", "미팅", "회의 잡", "초대",
    "email", "e-mail", "mail", "send", "calendar", "schedule", "meeting", "invite",
)
_QUESTION = re.compile(
    r"[?？]\s*$|며칠|몇\s*(?:일|시간|명|개|번|원|퍼센트)|언제|어떻게|무엇|뭐|무슨|어디|누가|얼마|인가요|나요|있나요|되나요|"
    r"알려\s*(?:줘|주세요)|^(?:what|when|how|which|who|why|where|is|are|can|do|does)\b",
    re.IGNORECASE,
)

ROUTER_PROMPT = """사용자의 메시지를 분류하세요.
- "qa": 문서의 몇 구절로 답할 수 있는 질문 (예: "연차는 며칠인가요?", "출장 신청은 언제까지?")
- "agent": 문서 전체가 필요한 작업(요약, 비교, 보고서 작성) 또는 실행(메일 보내기, 일정 만들기)
reason은 짧게 쓰세요."""


class RouteDecision(BaseModel):
    route: Route
    reason: str = Field(max_length=200)


@dataclass(frozen=True)
class RouterResult:
    route: Route
    reason: str
    source: RouteSource


def wants_action(message: str) -> bool:
    lowered = message.lower()
    return any(word in lowered for word in ACTION_WORDS)


def rule_route(message: str) -> RouterResult | None:
    lowered = message.lower() + " "
    for word in AGENT_WORDS:
        if word in lowered:
            return RouterResult("agent", f"keyword '{word.strip()}'", "rule")
    if _QUESTION.search(message.strip()):
        return RouterResult("qa", "looks like a question", "rule")
    return None


async def classify(message: str, gateway: LLMGateway, *, timeout_s: float = 6.0) -> RouterResult:
    ruled = rule_route(message)
    if ruled is not None:
        return ruled
    try:
        async with asyncio.timeout(timeout_s):
            result = await gateway.generate_json(
                [ChatMessage(role="system", content=ROUTER_PROMPT), ChatMessage(role="user", content=message[:1000])],
                RouteDecision, task="fast", temperature=0.0, max_tokens=80,
            )
        return RouterResult(result.data.route, result.data.reason, "llm")
    except (LLMError, TimeoutError) as err:
        logger.info("router_fallback_to_qa error=%s", type(err).__name__)
        return RouterResult("qa", "router failed, using Q&A", "fallback")
