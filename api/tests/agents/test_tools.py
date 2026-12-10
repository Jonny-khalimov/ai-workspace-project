"""Tools offline: tool calling in the gateway, summarize (map-reduce + cache), compare (v1 vs v2),
report (5 sections), recipient allowlist (proposed AND edited payloads), .ics."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

import core.agents.tools.compare as compare_module
import core.agents.tools.summarize as summarize_module
from core.agents.tools.actions import PayloadError, build_ics, strip_citations, validate_payload
from core.agents.tools.base import AgentConfig, ToolContext
from core.agents.tools.chunks import DocChunk
from core.agents.tools.compare import CompareArgs, diff_articles, extract_articles, run_compare
from core.agents.tools.recipients import RecipientError, check_recipients
from core.agents.tools.report import SECTIONS, ReportArgs, render_report_docx, run_report, search_topic
from core.agents.tools.summarize import SummarizeArgs, drop_unfinished, make_batches, run_summarize, select_chunks
from core.llm.catalog import ModelSpec
from core.llm.types import ChatMessage, ToolSpec
from core.rag.prompt import format_source
from core.tokens import estimate_tokens
from tests.agents.fakes import (
    CLAIMS,
    COLLEAGUE,
    DOC_V1,
    DOC_V2,
    ME,
    ME_EMAIL,
    ORG,
    TEAM,
    FakeAgentStore,
    FakeSearch,
    RecordingEmail,
    ScriptedModel,
    agent_gateway,
    call,
    claims_for,
    docs,
    rules_chunks,
    turn,
)
from tests.fixtures.make_fixtures import make_rules_docx, make_rules_v2_docx
from tests.llm.fakes import make_gateway, ref

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def ctx_for(model: ScriptedModel, *, store: FakeAgentStore | None = None, search: FakeSearch | None = None,
            config: AgentConfig | None = None) -> ToolContext:
    store = store or FakeAgentStore(documents_list=docs())
    return ToolContext(
        run_id=uuid4(), user_id=ME, user_email=ME_EMAIL, user_name="나", org_id=ORG, claims=CLAIMS, team_ids=[TEAM],
        conversation_id=uuid4(), language="ko", pool=None, store=store,  # type: ignore[arg-type]
        gateway=agent_gateway(model), searcher=search or FakeSearch(), email=RecordingEmail(),
        config=config or AgentConfig(), documents=store.documents_list, members=store.members_list,
    )


# ---- gateway: tool calling ----------------------------------------------------------------


async def test_generate_with_tools_skips_models_without_tool_support() -> None:
    no_tools = ScriptedModel([turn(text="never")])
    tools = ScriptedModel([turn(call("search_documents", query="연차"))])
    gateway, _ = make_gateway(
        {"a": no_tools, "b": tools},
        [ref("a", "plain", ModelSpec(max_context_tokens=100_000)),
         ref("b", "tooly", ModelSpec(max_context_tokens=100_000, supports_tools=True))],
    )
    spec = ToolSpec(name="search_documents", description="search", parameters={"type": "object", "properties": {}})
    response = await gateway.generate_with_tools([ChatMessage(role="user", content="연차?")], [spec], task="agent")
    assert response.model == "tooly" and response.fallback_used
    assert [c.name for c in response.tool_calls] == ["search_documents"]
    assert no_tools.offered == []  # never called: capabilities said no


def test_providers_convert_tool_messages() -> None:
    from core.llm.providers.gemini import SKIP_SIGNATURE, GeminiProvider
    from core.llm.providers.openai_compatible import OpenAICompatibleProvider
    from core.llm.types import ToolCall

    history = [
        ChatMessage(role="user", content="요약해줘"),
        ChatMessage(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="summarize_document", arguments={"document_id": "x"})]),
        ChatMessage(role="tool", content="요약 결과", tool_call_id="c1", name="summarize_document"),
    ]
    openai = OpenAICompatibleProvider(name="groq", api_key="test", base_url="http://localhost")
    messages = openai._to_messages("m", history)
    assert messages[1]["tool_calls"][0]["function"] == {"name": "summarize_document", "arguments": '{"document_id": "x"}'}
    assert messages[2] == {"role": "tool", "tool_call_id": "c1", "content": "요약 결과"}

    _, contents = GeminiProvider._to_contents(history)
    assert contents[1].role == "model" and contents[1].parts[0].function_call.name == "summarize_document"
    # A call from another provider has no thought signature: the documented skip value is sent.
    assert contents[1].parts[0].thought_signature == SKIP_SIGNATURE
    assert contents[2].role == "user" and contents[2].parts[0].function_response.response == {"result": "요약 결과"}


# ---- summarize: map-reduce + cache --------------------------------------------------------


def test_batches_fit_the_token_budget() -> None:
    chunks = rules_chunks(make_rules_docx())
    sources = [c.source(i, DOC_V1, "취업규칙") for i, c in enumerate(chunks, start=1)]
    batches = make_batches(sources, budget_tokens=500)
    assert len(batches) > 2
    assert [s.n for b in batches for s in b] == [s.n for s in sources]  # every chunk once, in order
    for batch in batches:
        assert sum(estimate_tokens(format_source(s)) for s in batch) <= 500 or len(batch) == 1


def test_big_documents_are_summarized_section_by_section() -> None:
    chunks = rules_chunks(make_rules_docx())
    selection = select_chunks(chunks, max_chunks=6)
    assert selection.partial and len(selection.chunks) <= 6 and selection.total == len(chunks)
    covered = {c.heading_path[1] for c in selection.chunks if len(c.heading_path) > 1}
    assert covered == {"제1장 총칙", "제2장 근무", "제3장 휴가 및 경비", "부칙"}  # every chapter, not just the start


async def test_summary_is_map_reduced_then_cached_per_document_version(monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = rules_chunks(make_rules_docx())
    cache: dict[tuple[Any, ...], dict[str, Any]] = {}

    async def load(ctx: Any, document_id: UUID, chunk_ids: list[UUID] | None = None) -> list[DocChunk]:
        return [c for c in chunks if chunk_ids is None or c.id in chunk_ids]

    async def cached(ctx: Any, document_id: UUID, updated_at: datetime, focus: str) -> dict[str, Any] | None:
        return cache.get((document_id, updated_at, focus))

    async def store(ctx: Any, *, document_id: UUID, updated_at: datetime, focus: str, summary: str,
                    chunk_ids: list[UUID], chunk_count: int, partial: bool, **_: Any) -> None:
        cache[(document_id, updated_at, focus)] = {"summary": summary, "chunk_ids": chunk_ids,
                                                   "chunk_count": chunk_count, "partial": partial}

    monkeypatch.setattr(summarize_module, "load_chunks", load)
    monkeypatch.setattr(summarize_module, "cached_summary", cached)
    monkeypatch.setattr(summarize_module, "store_summary", store)

    model = ScriptedModel([], texts=[f"### 부분 {i}\n- 내용 [{i}]" for i in range(1, 30)])
    ctx = ctx_for(model, config=AgentConfig(summary_batch_tokens=600))
    ctx.source_offset = 3  # the run already has 3 sources: ours start at [4]
    out = await run_summarize(ctx, SummarizeArgs(document_id=DOC_V1))
    maps = [p for p in model.generate_prompts if "일부입니다" in p[0].content]
    reduces = [p for p in model.generate_prompts if "부분 요약들" in p[0].content]
    assert len(maps) > 1 and len(reduces) >= 1
    for prompt in maps:
        assert estimate_tokens(prompt[1].content) <= 600 + 50  # each map batch within the budget
    assert out.sources and all(s.n > 3 for s in out.sources)  # globally numbered after the run's sources
    assert "[4]" in out.content and len(cache) == 1

    calls_before = len(model.generate_prompts)
    again = await run_summarize(ctx_for(model, config=AgentConfig(summary_batch_tokens=600)), SummarizeArgs(document_id=DOC_V1))
    assert len(model.generate_prompts) == calls_before  # cache hit: no LLM call
    assert again.artifact and again.artifact["cached"] is True

    # A new document version (reprocessed: new updated_at) is summarized again.
    store_v2 = FakeAgentStore(documents_list=[d if d.id != DOC_V1 else type(d)(d.id, d.title, d.team_id, d.updated_at + timedelta(hours=1)) for d in docs()])
    await run_summarize(ctx_for(model, store=store_v2, config=AgentConfig(summary_batch_tokens=600)), SummarizeArgs(document_id=DOC_V1))
    assert len(model.generate_prompts) > calls_before and len(cache) == 2


# ---- compare: v1 vs v2 ----------------------------------------------------------------------


def test_compare_finds_the_four_changes_between_v1_and_v2() -> None:
    old = extract_articles(rules_chunks(make_rules_docx()))
    new = extract_articles(rules_chunks(make_rules_v2_docx(), "취업규칙 v2"))
    changes = diff_articles(old, new)
    assert {(c.type, c.label) for c in changes} == {
        ("changed", "제5조(휴게)"), ("changed", "제10조(연차휴가)"), ("removed", "제14조(법인카드)"), ("added", "제16조(재택근무)"),
    }
    leave = next(c for c in changes if c.label == "제10조(연차휴가)")
    assert "15일" in leave.old_excerpt and "16일" in leave.new_excerpt
    # 부칙 제1조(시행일) is not confused with 제1조(목적).
    assert not any("시행일" in c.label or "목적" in c.label for c in changes)


async def test_compare_tool_returns_table_and_cited_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    v1, v2 = rules_chunks(make_rules_docx()), rules_chunks(make_rules_v2_docx(), "취업규칙 v2")

    async def load(ctx: Any, document_id: UUID, chunk_ids: list[UUID] | None = None) -> list[DocChunk]:
        return v1 if document_id == DOC_V1 else v2

    monkeypatch.setattr(compare_module, "load_chunks", load)
    descriptions = {"items": [{"index": 2, "description": "연차휴가가 15일에서 16일로 늘었습니다."}]}
    model = ScriptedModel([], json=[json.dumps(descriptions, ensure_ascii=False)])
    out = await run_compare(ctx_for(model), CompareArgs(document_id_a=DOC_V1, document_id_b=DOC_V2))
    assert out.artifact is not None
    table = out.artifact["table"]
    assert table.splitlines()[0] == "| 조항 | 변경 유형 | 이전 | 이후 |"
    assert len(table.splitlines()) == 2 + 4
    assert "신설" in table and "삭제" in table and "변경" in table
    assert "연차휴가가 15일에서 16일로 늘었습니다." in out.content
    assert len(out.sources) == 6  # 2 changed (old+new) + 1 removed (old) + 1 added (new)
    assert all(c["citations"] for c in out.artifact["changes"])


# ---- report -----------------------------------------------------------------------------------


async def test_report_has_all_five_sections_and_is_saved() -> None:
    draft = {"title": "연차 제도 개선 보고서", "overview": "- 연차 제도 검토 [1]", "current": "- 연차 15일 [1]",
             "problems": "- 사용률 확인 필요", "improvements": "- 이월 제도 검토", "effects": "- 만족도 향상"}
    store = FakeAgentStore(documents_list=docs())
    model = ScriptedModel([], json=[json.dumps(draft, ensure_ascii=False)])
    out = await run_report(ctx_for(model, store=store), ReportArgs(topic="연차 제도 개선"))
    assert out.artifact and out.artifact["kind"] == "report"
    markdown = out.artifact["markdown"]
    for _, heading in SECTIONS:
        assert f"## {heading}" in markdown
    assert markdown.startswith("# 연차 제도 개선 보고서")
    assert len(store.reports) == 1 and out.artifact["citations"][0]["n"] == 1
    docx = render_report_docx(draft["title"], draft, out.artifact["citations"], markdown)
    from docx import Document
    import io

    text = "\n".join(p.text for p in Document(io.BytesIO(docx)).paragraphs)
    assert "1. 개요" in text and "5. 기대효과" in text and "연차 15일 [1]" in text


async def test_english_mode_report_has_english_sections_and_the_language_rule() -> None:
    from dataclasses import replace

    from core.agents.tools.report import SECTIONS_EN

    draft = {"title": "Annual Leave Report", "overview": "- Leave policy review [1]", "current": "- 15 days [1]",
             "problems": "- Usage unknown", "improvements": "- Carry-over", "effects": "- Satisfaction"}
    model = ScriptedModel([], json=[json.dumps(draft)])
    ctx = replace(ctx_for(model), language="en")
    out = await run_report(ctx, ReportArgs(topic="연차 제도 개선"))
    assert out.artifact
    for _, heading in SECTIONS_EN:
        assert f"## {heading}" in out.artifact["markdown"]
    prompt = "\n".join(m.content for m in model.generate_prompts[-1])
    assert "ANSWER LANGUAGE: English" in prompt and "[n]" in prompt  # citation rule kept


async def test_report_without_relevant_sources_refuses() -> None:
    from core.agents.tools.base import ToolError

    with pytest.raises(ToolError):
        await run_report(ctx_for(ScriptedModel([]), search=FakeSearch(relevant=False)), ReportArgs(topic="주차 요금"))


# ---- recipient allowlist ---------------------------------------------------------------------


def test_allowlist_blocks_outside_and_too_many_recipients() -> None:
    allowed = {ME_EMAIL, COLLEAGUE}
    assert check_recipients([" Minji@Company.test ", COLLEAGUE], allowed, max_recipients=5) == [COLLEAGUE]
    with pytest.raises(RecipientError, match="attacker@evil.com"):
        check_recipients([COLLEAGUE, "attacker@evil.com"], allowed, max_recipients=5)
    with pytest.raises(RecipientError):
        check_recipients([f"u{i}@company.test" for i in range(6)], {f"u{i}@company.test" for i in range(6)}, max_recipients=5)
    with pytest.raises(RecipientError):
        check_recipients([], allowed, max_recipients=5)


async def test_edited_payload_goes_through_the_same_allowlist() -> None:
    store = FakeAgentStore()
    allowed = {ME_EMAIL, COLLEAGUE}
    ok = await validate_payload("send_email", {"to": [ME_EMAIL], "subject": "보고서", "body": "첨부합니다."},
                                allowed=allowed, max_recipients=5, store=store, claims=CLAIMS)  # type: ignore[arg-type]
    assert ok["to"] == [ME_EMAIL]
    with pytest.raises(PayloadError, match="attacker@evil.com"):
        await validate_payload("send_email", {"to": ["attacker@evil.com"], "subject": "x", "body": "y"},
                               allowed=allowed, max_recipients=5, store=store, claims=CLAIMS)  # type: ignore[arg-type]
    with pytest.raises(PayloadError, match="evil"):
        await validate_payload("create_calendar_event",
                               {"title": "회의", "start": "2026-12-15T15:00:00", "attendees": ["boss@evil.com"]},
                               allowed=allowed, max_recipients=5, store=store, claims=CLAIMS)  # type: ignore[arg-type]
    # Someone else's report can't be attached.
    report_id = uuid4()
    store.reports[report_id], store.report_owner[report_id] = {"title": "남의 보고서"}, uuid4()
    with pytest.raises(PayloadError, match="보고서"):
        await validate_payload("send_email", {"to": [ME_EMAIL], "subject": "x", "body": "y", "attach_report_id": str(report_id)},
                               allowed=allowed, max_recipients=5, store=store, claims=claims_for(ME))  # type: ignore[arg-type]


async def test_calendar_payload_is_seoul_time_with_default_one_hour() -> None:
    payload = await validate_payload(
        "create_calendar_event", {"title": "연차 제도 회의", "start": "2026-12-15T15:00:00"},
        allowed=set(), max_recipients=5, store=FakeAgentStore(), claims=CLAIMS,  # type: ignore[arg-type]
    )
    assert payload["start"] == "2026-12-15T15:00:00+09:00" and payload["end"] == "2026-12-15T16:00:00+09:00"
    ics = build_ics(payload, uid="abc@test", organizer=ME_EMAIL, now=datetime(2026, 12, 7, tzinfo=UTC))
    assert "DTSTART;TZID=Asia/Seoul:20261215T150000" in ics and "SUMMARY:연차 제도 회의" in ics
    assert ics.endswith("\r\n") and all(len(line.encode()) <= 75 for line in ics.split("\r\n"))
    with pytest.raises(PayloadError):
        await validate_payload("create_calendar_event", {"title": "x", "start": "2026-12-15T15:00:00", "end": "2026-12-15T14:00:00"},
                               allowed=set(), max_recipients=5, store=FakeAgentStore(), claims=CLAIMS)  # type: ignore[arg-type]


def test_cut_off_summary_drops_the_unfinished_line() -> None:
    text = "### 제3장\n* 연차는 15일 [10]\n* 경비는 매월 말일까지 정산하며, 회사는 증빙이 없는"
    assert drop_unfinished(text, tokens_out=1200, max_tokens=1200) == "### 제3장\n* 연차는 15일 [10]"
    assert drop_unfinished(text, tokens_out=300, max_tokens=1200) == text  # finished normally: unchanged


def test_report_searches_the_subject_not_the_report_words() -> None:
    assert search_topic("연차휴가 제도 개선") == "연차휴가 제도"
    assert search_topic("출장비 정산에 대한 개선 방안 보고서") == "출장비 정산"
    assert search_topic("보고서") == "보고서"  # nothing left: keep the original


def test_email_draft_drops_chat_citation_markers() -> None:
    assert strip_citations("연차가 16일로 늘었습니다 [3][4].\n재택근무 신설 [6]") == "연차가 16일로 늘었습니다.\n재택근무 신설"
