"""Router: cheap rules first, the fast model only when unclear, any failure -> "qa"."""

import pytest

from core.agents.router import classify, rule_route, wants_action
from core.llm.errors import PermanentError
from tests.llm.fakes import FakeProvider, make_gateway, ref

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize("message", [
    "취업규칙을 요약해줘", "취업규칙 v1과 v2를 비교해줘", "연차 제도 개선에 대한 보고서 초안 작성해줘",
    "그 보고서를 나에게 메일로 보내줘", "다음 주 화요일 오후 3시에 회의 일정 잡아줘", "Summarize the handbook",
    "Please email this to Minji",
])
def test_agent_keywords_route_to_agent_without_llm(message: str) -> None:
    decision = rule_route(message)
    assert decision is not None and decision.route == "agent" and decision.source == "rule"


@pytest.mark.parametrize("message", ["연차는 며칠이에요?", "출장 신청은 언제까지 해야 하나요", "What is the sick leave policy?"])
def test_questions_route_to_qa_without_llm(message: str) -> None:
    decision = rule_route(message)
    assert decision is not None and decision.route == "qa"


def test_action_words_are_detected() -> None:
    assert wants_action("그 보고서를 나에게 메일로 보내줘")
    assert wants_action("회의 일정 잡아줘")
    assert not wants_action("이 문서 요약해줘")  # a summary request never gets email tools


async def test_unclear_message_asks_the_fast_model() -> None:
    provider = FakeProvider("p", {"m": ['{"route": "agent", "reason": "whole document"}']})
    gateway, _ = make_gateway({"p": provider}, [ref("p", "m")])
    decision = await classify("취업규칙 전체 훑어보기", gateway)
    assert (decision.route, decision.source) == ("agent", "llm")
    assert provider.calls == ["m"]


async def test_router_failure_falls_back_to_qa() -> None:
    provider = FakeProvider("p", {"m": [PermanentError("bad", provider="p", model="m", status_code=400)]})
    gateway, _ = make_gateway({"p": provider}, [ref("p", "m")])
    decision = await classify("취업규칙 전체 훑어보기", gateway)
    assert (decision.route, decision.source) == ("qa", "fallback")


async def test_invalid_router_json_falls_back_to_qa() -> None:
    provider = FakeProvider("p", {"m": ['{"route": "maybe"}']})
    gateway, _ = make_gateway({"p": provider}, [ref("p", "m")])
    decision = await classify("취업규칙 전체 훑어보기", gateway)
    assert decision.route == "qa"
