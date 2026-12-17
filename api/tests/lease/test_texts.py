"""The LLM only explains and answers; signatures, bot check and downloads."""

import io
from typing import Any

import httpx
import pymupdf
import pytest
from docx import Document

from apps.lease import rules
from apps.lease.ask import NOT_FOUND, LeaseAnswer, ask, context_items
from apps.lease.explain import LeaseExplanation, explain, facts_for_model
from apps.lease.export import report_docx, report_pdf
from apps.lease.money import won_ko
from apps.lease.schemas import ChatTurn, CheckRequest, SignedReport
from apps.lease.service import LeaseService
from core.security.signing import SignatureInvalidError, Signer
from core.security.turnstile import DUMMY_TOKEN, FAKE_TOKEN, FakeVerifier, TurnstileVerifier
from core.llm.errors import AllModelsFailedError
from tests.lease.conftest import MakeContext, contract, mortgage, registry

pytestmark = pytest.mark.anyio


class Scripted:
    """A gateway that returns one prepared JSON answer and remembers the prompt."""

    def __init__(self, answer: dict[str, Any] | None) -> None:
        self.answer, self.prompt = answer, ""

    async def generate_json(self, messages: Any, schema: Any, **_: Any) -> Any:
        self.prompt = "\n".join(m.content for m in messages)
        if self.answer is None:
            raise AllModelsFailedError("lease", [])
        return type("Result", (), {"data": schema.model_validate(self.answer)})()


def risky(ctx: MakeContext) -> list:
    return rules.run_checks(ctx(contract(deposit=500_000_000, landlord="박영수"), registry(mortgages=[mortgage(90_000_000)])))


def explanation(*items: dict[str, str], ko: str = "확인이 필요합니다.", en: str = "Please check.") -> dict[str, Any]:
    return LeaseExplanation(summary_ko=ko, summary_en=en, items=items).model_dump()  # type: ignore[arg-type]


# --- explanations ------------------------------------------------------------------------------


async def test_only_known_checks_and_known_numbers_are_accepted(ctx: MakeContext) -> None:
    checks = risky(ctx)
    gateway = Scripted(explanation(
        {"id": "jeonse_ratio", "ko": "보증금이 집값의 83.3%라서 위험해요.", "en": "The deposit is 83.3% of the price."},
        {"id": "owner", "ko": "3년 안에 5천만 원을 잃을 수 있어요.", "en": "You may lose money."},  # invented numbers
        {"id": "asbestos", "ko": "석면이 있어요.", "en": "There is asbestos."},  # an invented risk
        {"id": "amounts", "ko": "이 계약은 안전합니다.", "en": "Fine."},  # a promise
        {"id": "term", "ko": "기간이 충분해요.", "en": "It is safe to sign."},
    ))  # fmt: skip
    summary, texts = await explain(gateway, checks)  # type: ignore[arg-type]
    assert set(texts) == {"jeonse_ratio"} and summary is not None


async def test_bad_summary_falls_back_and_no_model_is_no_problem(ctx: MakeContext) -> None:
    checks = risky(ctx)
    summary, _ = await explain(Scripted(explanation(ko="위험이 99% 입니다.")), checks)  # type: ignore[arg-type]
    assert summary is None
    assert await explain(Scripted(None), checks) == (None, {})  # type: ignore[arg-type]


def test_the_model_sees_no_names_and_no_clauses(ctx: MakeContext) -> None:
    text = str(facts_for_model(risky(ctx)))
    assert "박영수" not in text and "김철수" not in text and "가상동" not in text and "납세증명서를 잔금일 전에" not in text


# --- report, questions, downloads ---------------------------------------------------------------


@pytest.fixture
async def signed(service: LeaseService) -> SignedReport:
    home = contract(address="서울특별시 가상구 가상동 200", landlord="박영수")
    home.clauses[1].flagged = True
    return await service.report(CheckRequest(session="-", contract=home, registry=registry(mortgages=[mortgage(96_000_000)])))


async def test_answer_needs_a_citation_and_known_numbers(signed: SignedReport) -> None:
    async def answer(**data: Any) -> Any:
        gateway = Scripted(LeaseAnswer(**data).model_dump())
        return await ask(gateway, signed.report, "보증금이 얼마예요?", "ko")  # type: ignore[arg-type]

    good = await answer(found=True, answer="보증금은 3억 원입니다.", citations=["field.deposit", "field.invented"])
    assert good.found and [c.id for c in good.citations] == ["field.deposit"]
    for bad in (
        {"found": True, "answer": "보증금은 3억 원입니다.", "citations": []},
        {"found": True, "answer": "보증금은 3억 원입니다.", "citations": ["field.invented"]},
        {"found": True, "answer": "보증금은 4억 원입니다.", "citations": ["field.deposit"]},
        {"found": False, "answer": "모르겠어요", "citations": ["field.deposit"]},
    ):
        result = await answer(**bad)
        assert not result.found and result.answer == NOT_FOUND.ko and result.citations == []


async def test_names_ids_and_flagged_clauses_never_reach_the_model(signed: SignedReport) -> None:
    gateway = Scripted(LeaseAnswer(found=False, answer="").model_dump())
    history = [ChatTurn(role="user", text="홍길동 900101-1234567")]
    await ask(gateway, signed.report, "박영수 010-1234-5678 는 누구예요?", "en", history)  # type: ignore[arg-type]
    for hidden in ("박영수", "김철수", "홍길동", "1234-5678", "1234567", 'id="clause.2"'):
        assert hidden not in gateway.prompt
    assert "clause.1" in gateway.prompt and "ANSWER LANGUAGE: English" in gateway.prompt


async def test_ask_offline(service: LeaseService, signed: SignedReport) -> None:
    answer = await ask(service.gateway, signed.report, "보증금은 얼마인가요?", "ko")
    assert answer.found and "3억 원" in answer.answer and answer.citations[0].id == "field.deposit"
    assert not (await ask(service.gateway, signed.report, "오늘 날씨는?", "ko")).found
    assert len({i.id for i in context_items(signed.report)}) == len(context_items(signed.report))


@pytest.mark.parametrize("language", ["ko", "en"])
async def test_pdf_and_docx_have_the_disclaimer_top_and_bottom(signed: SignedReport, language: Any) -> None:
    disclaimer = getattr(signed.report.disclaimer, language)[:20]
    with pymupdf.open(stream=report_pdf(signed.report, language), filetype="pdf") as doc:
        pages = [" ".join(p.get_text().split()) for p in doc]
    assert pages[0].count(disclaimer) == 2 and all(disclaimer in p for p in pages)  # title page + every footer
    assert pages[-1].count(disclaimer) == 2 and "�" not in "".join(pages)
    assert ("위험" in pages[0]) and ("84.9 m²" in "".join(pages))
    docx = Document(io.BytesIO(report_docx(signed.report, language)))
    texts = [p.text for p in docx.paragraphs if p.text]
    assert texts[1].startswith(disclaimer) and texts[-1].startswith(disclaimer)


async def test_changed_or_expired_reports_are_refused(service: LeaseService, signed: SignedReport) -> None:
    service.signer.check_report(signed.report, signed.signature)
    again = SignedReport.model_validate_json(signed.model_dump_json())  # what the browser sends back
    service.signer.check_report(again.report, again.signature)
    again.report.overall = "ok"
    with pytest.raises(SignatureInvalidError):
        service.signer.check_report(again.report, again.signature)
    late = Signer(service.signer.key, service.signer.ttl_s, clock=lambda: signed.report.created_at.timestamp() + 3 * 3600 + 1)
    with pytest.raises(SignatureInvalidError):
        late.check_report(signed.report, signed.signature)


def test_sessions() -> None:
    now = [1000.0]
    signer = Signer(b"k" * 32, 60, clock=lambda: now[0])
    token = signer.new_session()
    assert len(signer.read_session(token)) == 32
    for bad in (token[:-1] + ("0" if token[-1] != "0" else "1"), "x", "a.b", "", "é.é", Signer(b"z" * 32, 60).new_session()):
        with pytest.raises(SignatureInvalidError):
            signer.read_session(bad)
    now[0] += 61
    with pytest.raises(SignatureInvalidError):
        signer.read_session(token)
    assert Signer.from_secret("s", 1, b"page").key == Signer.from_secret("s", 1, b"page").key != Signer.from_secret("t", 1, b"page").key


# --- Turnstile ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("body", "result"), [
    ({"success": True, "hostname": "example.com"}, "ok"),  # a testing key: no "action" in the answer
    ({"success": True, "action": "lease"}, "ok"), ({"success": True, "action": "login"}, "failed"),
    ({"success": False, "error-codes": ["invalid-input-response"]}, "failed"),
    ({"success": False, "error-codes": ["timeout-or-duplicate"]}, "failed"),
    ({"success": False, "error-codes": ["invalid-input-secret"]}, "unavailable"),
])  # fmt: skip
async def test_turnstile(body: dict[str, Any], result: str) -> None:
    seen: list[bytes] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return httpx.Response(200, json=body)

    verifier = TurnstileVerifier("secret", "lease", httpx.AsyncClient(transport=httpx.MockTransport(server)))
    assert await verifier.verify("token") == result and seen == [b"secret=secret&response=token"]
    assert await verifier.verify("") == "failed" and len(seen) == 1


async def test_turnstile_down_is_closed_not_open() -> None:
    verifier = TurnstileVerifier("s", "lease", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(502, text="x"))))
    assert await verifier.verify("token") == "unavailable"


async def test_fake_mode_takes_the_stub_and_cloudflares_dummy_token() -> None:
    verdicts = [await FakeVerifier().verify(t) for t in (FAKE_TOKEN, DUMMY_TOKEN, "anything", "")]
    assert verdicts == ["ok", "ok", "failed", "failed"]


@pytest.mark.parametrize(("amount", "text"), [
    (250_000_000, "2억 5,000만 원"), (300_000_000, "3억 원"), (600_000, "60만 원"), (0, "0원"), (1_234_567, "1,234,567원"),
])  # fmt: skip
def test_won_ko(amount: int, text: str) -> None:
    assert won_ko(amount) == text
