"""Offline: number protection, structure, glossary, batching budgets and the translator loop."""

import io
import json

import pytest
from docx import Document as DocxDocument

from app.config import Settings
from core.ingestion.models import Block, ParsedDocument
from core.llm.errors import PermanentError
from core.llm.gateway import LLMGateway
from core.translation.batching import cost, make_plan, units_from_blocks
from core.translation.export import to_docx, to_markdown
from core.translation.glossary import Glossary
from core.translation.languages import ENGLISH, UnsupportedLanguageError, get_language
from core.translation.models import TranslatedBlock, TranslationUnit
from core.translation.numbers import missing_numbers, source_numbers
from core.translation.prompt import overhead_tokens
from core.translation.service import DocumentTranslator, TranslationConfig, merge_parts
from core.translation.structure import enforce_article_label, keep_list_marker, parse_table, render_table, same_shape
from core.llm.catalog import ModelSpec
from tests.llm.fakes import FakeProvider, Outcome, make_gateway, ref

pytestmark = pytest.mark.anyio

TABLE = "| 구분 | 일수 |\n| --- | --- |\n| 결혼 | 5일 |\n| 사망 | 3일 |"


# ---- languages -------------------------------------------------------------------------------


def test_unknown_target_language_is_rejected() -> None:
    assert get_language("en") is ENGLISH
    with pytest.raises(UnsupportedLanguageError):
        get_language("xx")


# ---- number protection -----------------------------------------------------------------------


@pytest.mark.parametrize(("source", "good"), [
    ("연차휴가는 15일을 부여한다.", "15 days of annual paid leave are given."),
    ("월 200만원을 지급한다.", "KRW 2,000,000 is paid per month."),
    ("월 200만원을 지급한다.", "KRW 2 million is paid per month."),
    ("2026년 3월 1일부터 시행한다.", "Effective from March 1, 2026."),
    ("수습기간은 3개월로 한다.", "The probation period is three months."),
    ("1억 5천만원", "KRW 150 million"),
    ("숙박비는 1박당 10만 원, 식비는 1식당 1만 2천 원", "Lodging: 100,000 won per night; meals 12,000 won per meal."),
    ("1회 30만 원을 초과하는 회의비", "Meeting expenses exceeding 300,000 won per instance"),
])
def test_numbers_found_in_a_good_translation(source: str, good: str) -> None:
    assert missing_numbers(source, good, ENGLISH) == []


def test_changed_or_dropped_numbers_are_reported() -> None:
    assert missing_numbers("연차휴가는 15일을 부여한다.", "16 days of leave are given.", ENGLISH) == ["15"]
    assert missing_numbers("월 200만원 지급", "A monthly salary is paid.", ENGLISH) == ["2000000"]
    assert "2026" in missing_numbers("2026년 3월 1일", "March 1", ENGLISH)


def test_article_numbers_are_numbers_too() -> None:
    assert "10" in source_numbers("제10조(연차휴가)")


# ---- structure -------------------------------------------------------------------------------


def test_article_label_keeps_the_korean_number() -> None:
    fixed = enforce_article_label("제10조(연차휴가)", "Annual Paid Leave", ENGLISH)
    assert fixed.startswith("Article 10 (제10조)") and "Annual Paid Leave" in fixed
    already = "Article 10 (제10조) Annual Paid Leave"
    assert enforce_article_label("제10조(연차휴가)", already, ENGLISH) == already
    assert enforce_article_label("연차휴가", "Annual leave", ENGLISH) == "Annual leave"


def test_list_marker_is_kept() -> None:
    assert keep_list_marker("1. 결혼한 경우", "When married").startswith("1. ")
    assert keep_list_marker("- 본인 결혼", "- Own wedding") == "- Own wedding"


def test_tables_are_parsed_and_rendered_cell_by_cell() -> None:
    rows = parse_table(TABLE)
    assert rows == [["구분", "일수"], ["결혼", "5일"], ["사망", "3일"]]
    rendered = render_table([["Type", "Days"], ["Wedding", "5 days"], ["Death", "3 days"]])
    assert parse_table(rendered) == [["Type", "Days"], ["Wedding", "5 days"], ["Death", "3 days"]]
    assert rendered.splitlines()[1].startswith("| ---")
    assert not same_shape(rows, [["Type", "Days"], ["Wedding", "5 days"]])


# ---- glossary --------------------------------------------------------------------------------


def test_hr_glossary_finds_the_longest_terms() -> None:
    glossary = Glossary.for_language("en")
    found = {t.source for t in glossary.find("통상임금과 퇴직금, 4대보험 및 경조사휴가")}
    assert {"통상임금", "퇴직금", "4대보험", "경조사휴가"} <= found
    assert glossary.missing("연차휴가 15일", "15 days of vacation") == ["연차휴가"]


def test_company_terms_override_the_default() -> None:
    glossary = Glossary.for_language("en", {"연차휴가": "PTO", "리프레시휴가": "refresh leave"})
    targets = {t.source: t.target for t in glossary.find("연차휴가와 리프레시휴가")}
    assert targets == {"연차휴가": "PTO", "리프레시휴가": "refresh leave"}


# ---- batching --------------------------------------------------------------------------------


def blocks(n: int, chars: int = 300) -> list[Block]:
    return [Block(type="paragraph", text=f"제{i}조 " + "근로자는 회사의 규정을 준수한다. " * (chars // 18), order=i)
            for i in range(n)]


def test_every_batch_fits_the_budget() -> None:
    glossary = Glossary.for_language("en")
    units = units_from_blocks(blocks(60))
    plan = make_plan(units, glossary, budget_tokens=2000, overhead_tokens=600, max_items=40, max_output_tokens=900)
    assert plan.calls > 1
    for batch in plan.batches:
        assert plan.overhead_tokens + sum(cost(u, glossary) for u in batch) <= plan.budget_tokens
        assert len(batch) <= 40
    assert [u.order for u in plan.units] == list(range(60))  # document order kept, nothing lost


def test_max_items_limits_a_batch() -> None:
    units = units_from_blocks(blocks(10, chars=20))
    plan = make_plan(units, Glossary.for_language("en"), budget_tokens=100_000, overhead_tokens=500, max_items=3)
    assert [len(b) for b in plan.batches] == [3, 3, 3, 1]


def test_a_huge_table_is_split_by_rows_and_merged_back() -> None:
    rows = "\n".join(f"| 항목{i} | {i}일 |" for i in range(200))
    big = Block(type="table", text=f"| 구분 | 일수 |\n| --- | --- |\n{rows}", order=0)
    glossary = Glossary.for_language("en")
    plan = make_plan(units_from_blocks([big]), glossary, budget_tokens=1500, overhead_tokens=500,
                     max_output_tokens=600)
    parts = plan.units
    assert len(parts) > 1 and all(u.parts == len(parts) for u in parts)
    assert sum(len(u.rows) for u in parts) == 201
    for batch in plan.batches:
        assert plan.overhead_tokens + sum(cost(u, glossary) for u in batch) <= plan.budget_tokens
    translated = [TranslatedBlock(order=0, type="table", text=render_table(u.rows), status="done") for u in parts]
    merged = parse_table(merge_parts(translated).text)
    assert len(merged) == 201 and merged[0] == ["구분", "일수"] and merged[-1] == ["항목199", "199일"]


def test_budget_smaller_than_the_prompt_is_an_error() -> None:
    with pytest.raises(ValueError):
        make_plan([], Glossary.for_language("en"), budget_tokens=100, overhead_tokens=500)


def test_the_real_translate_chain_budget_fits_every_fallback() -> None:
    gateway = LLMGateway.from_settings(Settings(_env_file=None, llm_mode="fake"))  # type: ignore[call-arg]
    translator = DocumentTranslator(gateway, ENGLISH, Glossary.for_language("en"))
    smallest = min(m.spec.max_context_tokens for m in gateway.chains["translate"])
    assert overhead_tokens(ENGLISH) < translator.budget() <= smallest


# ---- the translator loop (scripted model replies) ----------------------------------------------


def reply(*items: dict[str, object]) -> str:
    return json.dumps({"items": list(items)})


def translator_with(outcomes: list[Outcome]) -> tuple[DocumentTranslator, FakeProvider]:
    provider = FakeProvider("p", {"m": outcomes})
    spec = ModelSpec(max_context_tokens=32_000, supports_json=True, supports_vision=False)
    gateway, _ = make_gateway({"p": provider}, [ref("p", "m", spec)])
    config = TranslationConfig(budget_tokens=4000)
    return DocumentTranslator(gateway, ENGLISH, Glossary.for_language("en"), config), provider


def doc(*bs: Block) -> ParsedDocument:
    return ParsedDocument(title="취업규칙", file_type="docx", blocks=list(bs))


async def test_good_reply_is_done_with_article_label_and_table_shape() -> None:
    translator, provider = translator_with([reply(
        {"id": 0, "text": "Annual paid leave: 15 days."},
        {"id": 1, "rows": [["Type", "Days"], ["Wedding", "5 days"], ["Death", "3 days"]]},
    )])
    out = await translator.translate(doc(
        Block(type="paragraph", text="제10조 연차휴가는 15일로 한다.", order=0),
        Block(type="table", text=TABLE, order=1),
    ))
    assert [b.status for b in out] == ["done", "done"]
    assert out[0].text.startswith("Article 10 (제10조)")
    assert parse_table(out[1].text)[2] == ["Death", "3 days"]
    assert len(provider.calls) == 1


async def test_wrong_number_is_retried_once_then_fixed() -> None:
    translator, provider = translator_with([
        reply({"id": 0, "text": "Annual paid leave is 16 days."}),
        reply({"id": 0, "text": "Annual paid leave is 15 days."}),
    ])
    out = await translator.translate(doc(Block(type="paragraph", text="연차휴가는 15일이다.", order=0)))
    assert out[0].status == "done" and "15" in out[0].text and out[0].attempts == 2
    assert len(provider.calls) == 2


async def test_still_wrong_after_retry_is_flagged() -> None:
    translator, provider = translator_with([reply({"id": 0, "text": "Annual paid leave is 16 days."})])
    out = await translator.translate(doc(Block(type="paragraph", text="연차휴가는 15일이다.", order=0)))
    assert out[0].status == "flagged" and out[0].missing_numbers == ["15"]
    assert len(provider.calls) == 2  # one retry, not more


async def test_glossary_miss_triggers_retry_but_not_a_flag() -> None:
    translator, _ = translator_with([reply({"id": 0, "text": "15 days of vacation."})])
    out = await translator.translate(doc(Block(type="paragraph", text="연차휴가 15일", order=0)))
    assert out[0].status == "done" and out[0].glossary_missing == ["연차휴가"]


async def test_failed_call_marks_blocks_failed_and_retry_only_redoes_them() -> None:
    translator, _ = translator_with([PermanentError("bad request", provider="p", model="m")])
    document = doc(Block(type="paragraph", text="연차휴가 15일", order=0),
                   Block(type="paragraph", text="수습 3개월", order=1))
    out = await translator.translate(document)
    assert {b.status for b in out} == {"failed"}
    assert translator.estimate_calls(document, only_orders={1}) == 1


async def test_progress_reports_each_batch() -> None:
    translator, _ = translator_with([reply({"id": 0, "text": "Hello 1"}), reply({"id": 1, "text": "Hello 2"})])
    translator.config = TranslationConfig(budget_tokens=4000, max_items_per_batch=1)
    seen: list[list[int]] = []

    async def progress(ready: list[TranslatedBlock]) -> None:
        seen.append([b.order for b in ready])

    await translator.translate(doc(Block(type="paragraph", text="안녕 1", order=0),
                                   Block(type="paragraph", text="안녕 2", order=1)), on_progress=progress)
    assert seen == [[0], [1]]


# ---- fake LLM mode end to end ------------------------------------------------------------------


async def test_fake_mode_translates_with_glossary_and_structure() -> None:
    gateway = LLMGateway.from_settings(Settings(_env_file=None, llm_mode="fake"))  # type: ignore[call-arg]
    translator = DocumentTranslator(gateway, ENGLISH, Glossary.for_language("en"))
    out = await translator.translate(doc(
        Block(type="heading", text="제10조(연차휴가)", order=0),
        Block(type="paragraph", text="연차휴가는 15일을 부여한다.", order=1),
        Block(type="table", text=TABLE, order=2),
    ))
    assert out[0].text.startswith("Article 10 (제10조)") and "annual paid leave" in out[0].text.lower()
    assert all(b.status == "done" for b in out)
    assert len(parse_table(out[2].text)) == 3


# ---- export ------------------------------------------------------------------------------------


def exported() -> list[TranslatedBlock]:
    return [
        TranslatedBlock(order=0, type="heading", text="Article 10 (제10조) Annual Paid Leave", status="done"),
        TranslatedBlock(order=1, type="paragraph", text="16 days.", status="flagged", missing_numbers=["15"]),
        TranslatedBlock(order=2, type="table", text=render_table([["Type", "Days"], ["Wedding", "5 days"]]),
                        status="done"),
    ]


def test_markdown_export_has_the_disclaimer_and_flags() -> None:
    md = to_markdown("취업규칙", exported(), ENGLISH)
    assert md.count(ENGLISH.disclaimer) >= 2
    assert "| Wedding | 5 days |" in md and "15" in md


def test_docx_export_has_the_disclaimer_and_the_table() -> None:
    data = to_docx("취업규칙", exported(), ENGLISH)
    document = DocxDocument(io.BytesIO(data))
    text = "\n".join(p.text for p in document.paragraphs)
    assert ENGLISH.disclaimer in text
    assert len(document.tables) == 1 and document.tables[0].cell(1, 0).text == "Wedding"


def test_unit_source_text_for_tables() -> None:
    unit = TranslationUnit(uid=0, order=0, type="table", rows=[["a", "1"]])
    assert unit.source_text == "a | 1"
