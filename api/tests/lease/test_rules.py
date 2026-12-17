"""Every deterministic rule with its edge cases. No LLM, no network."""

from datetime import date

import pytest

from apps.lease import rules
from apps.lease.checklist import get_checklist
from apps.lease.schemas import Check, Clause, Encumbrance, Status, Valuation
from tests.lease.conftest import GOOD_CLAUSES, TODAY, MakeContext, contract, mortgage, registry


def by_id(checks: list[Check]) -> dict[str, Check]:
    return {c.id: c for c in checks}


# --- 전세가율 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("deposit", "status", "shown"), [
    (299_000_000, "ok", "59.8%"), (349_999_999, "ok", "69.9%"),  # shown rounded down, never as the limit
    (350_000_000, "caution", "70.0%"), (399_999_999, "caution", "79.9%"),
    (400_000_000, "high", "80.0%"), (600_000_000, "high", "120.0%"),
])  # fmt: skip
def test_jeonse_ratio_thresholds(ctx: MakeContext, deposit: int, status: str, shown: str) -> None:
    check = rules.check_jeonse_ratio(ctx(contract(deposit=deposit), value=500_000_000))
    assert check.status == status and shown in check.finding.ko and shown in check.finding.en
    assert next(e for e in check.evidence if e.label.ko == "보증금").page == 1


def test_thresholds_are_settings(ctx: MakeContext) -> None:
    strict = ctx(contract(deposit=300_000_000), value=600_000_000, thresholds=rules.Thresholds(0.4, 0.5))
    assert rules.check_jeonse_ratio(strict).status == "high"


def test_no_price_or_no_deposit_is_unknown_never_ok(ctx: MakeContext) -> None:
    missing = rules.check_jeonse_ratio(ctx(value=None))
    assert missing.status == "unknown" and "12개월" in missing.finding.ko
    assert rules.check_jeonse_ratio(ctx(contract(deposit=None))).status == "unknown"


def test_every_valuation_problem_has_a_text() -> None:
    from typing import get_args

    from apps.lease.schemas import ValuationStatus

    assert set(rules.VALUATION_PROBLEMS) == set(get_args(ValuationStatus.__value__)) - {"ok"}


def test_multi_household_house_is_never_ok(ctx: MakeContext) -> None:
    """다가구: the other tenants' deposits are unknown. A high ratio is still high."""
    assert rules.check_jeonse_ratio(ctx(contract(building_type="detached", deposit=50_000_000))).status == "unknown"
    assert rules.check_jeonse_ratio(ctx(contract(building_type="detached", deposit=550_000_000))).status == "high"


# --- registry -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("landlord", "owners", "status"), [
    ("김철수", ["김철수"], "ok"), ("김 철수", ["김철수"], "ok"), ("주식회사 가상", ["(주)가상"], "ok"),
    ("김철수", ["박영수"], "high"), ("김철수", ["김철수", "이영희"], "caution"), ("김철수", ["박영수", "이영희"], "high"),
    (None, ["김철수"], "unknown"), ("김철수", [], "unknown"), ("김철수", ["김**"], "unknown"),
])  # fmt: skip
def test_owner(ctx: MakeContext, landlord: str | None, owners: list[str], status: str) -> None:
    c = ctx(contract(landlord=landlord), registry(owners=owners))
    assert c.registry and rules.check_owner(c, c.registry).status == status


@pytest.mark.parametrize("kind", rules.SERIOUS)
def test_serious_entry_is_high(ctx: MakeContext, kind: str) -> None:
    entry = Encumbrance(kind=kind, registered_on=date(2025, 1, 2), page=1)  # type: ignore[arg-type]
    c = ctx(r=registry(encumbrances=[entry]))
    assert c.registry and rules.check_rights(c, c.registry).status == "high"
    entry.cancelled = True  # 말소
    assert rules.check_rights(c, c.registry).status == "ok"


def test_other_entry_is_caution(ctx: MakeContext) -> None:
    c = ctx(r=registry(encumbrances=[Encumbrance(kind="other")]))
    assert c.registry and rules.check_rights(c, c.registry).status == "caution"


@pytest.mark.parametrize(("mortgages", "value", "status"), [
    ([], 600_000_000, "ok"),
    ([mortgage(100_000_000, cancelled=True)], 600_000_000, "ok"),
    ([mortgage(60_000_000)], 600_000_000, "caution"),  # 60%: small, but it is paid before the tenant
    ([mortgage(180_000_000)], 600_000_000, "high"),  # exactly 80%
    ([mortgage(100_000_000), mortgage(80_000_000)], 600_000_000, "high"),  # the sum counts
    ([mortgage(60_000_000)], None, "caution"),
    ([mortgage(None)], 600_000_000, "caution"),
    ([mortgage(None), mortgage(400_000_000)], 600_000_000, "high"),  # the readable one alone is too much
])  # fmt: skip
def test_mortgage(ctx: MakeContext, mortgages: list, value: int | None, status: str) -> None:
    c = ctx(r=registry(mortgages=mortgages), value=value)
    assert c.registry and rules.check_mortgage(c, c.registry).status == status


@pytest.mark.parametrize(("issued", "status"), [
    (TODAY, "ok"), (date(2026, 11, 16), "ok"), (date(2026, 11, 15), "caution"), (date(2020, 1, 1), "caution"),
    (None, "unknown"), (date(2027, 2, 1), "unknown"),
])  # fmt: skip
def test_registry_age(ctx: MakeContext, issued: date | None, status: str) -> None:
    c = ctx(r=registry(issue_date=issued))
    assert c.registry and rules.check_registry_age(c, c.registry).status == status


# --- contract ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("start", "end", "status"), [
    (date(2027, 1, 15), date(2029, 1, 14), "ok"), (date(2027, 1, 15), date(2029, 1, 15), "ok"),
    (date(2027, 1, 15), date(2029, 1, 13), "caution"), (date(2027, 1, 15), date(2028, 1, 14), "caution"),
    (date(2028, 2, 29), date(2030, 2, 28), "ok"),  # leap day
    (date(2027, 1, 15), date(2026, 1, 14), "caution"), (None, date(2029, 1, 14), "unknown"),
])  # fmt: skip
def test_term(ctx: MakeContext, start: date | None, end: date, status: str) -> None:
    assert rules.check_term(ctx(contract(start_date=start, end_date=end))).status == status


def test_amounts(ctx: MakeContext) -> None:
    assert rules.check_amounts(ctx()).status == "ok"
    assert rules.check_amounts(ctx(contract(interim_payment=100_000_000, balance=170_000_000))).status == "ok"
    wrong = rules.check_amounts(ctx(contract(balance=260_000_000)))
    assert wrong.status == "caution" and "1,000만 원" in wrong.finding.ko and "KRW 10,000,000" in wrong.finding.en
    assert rules.check_amounts(ctx(contract(balance=None))).status == "unknown"


@pytest.mark.parametrize(("changes", "status"), [
    ({}, "ok"), ({"balance_date": date(2027, 1, 10)}, "caution"), ({"balance_date": date(2027, 1, 20)}, "ok"),
    ({"interim_date": date(2027, 2, 1)}, "caution"), ({"balance_date": None}, "unknown"),
])  # fmt: skip
def test_schedule(ctx: MakeContext, changes: dict, status: str) -> None:
    assert rules.check_schedule(ctx(contract(**changes))).status == status


# --- special clauses ---------------------------------------------------------------------------


@pytest.mark.parametrize(("check", "text", "found"), [
    ("clause_no_new_mortgage", GOOD_CLAUSES[0], True),
    ("clause_no_new_mortgage", "임대인은 잔금일 익일까지 현재의 등기부 상태를 유지하기로 한다.", True),
    ("clause_no_new_mortgage", "임차인은 전입신고를 바로 한다.", False),
    ("clause_tax", GOOD_CLAUSES[1], True),
    ("clause_tax", "임대인은 미납 국세·지방세가 없음을 확인한다.", True),
    ("clause_tax", "관리비는 임차인이 낸다.", False),
    ("clause_guarantee", GOOD_CLAUSES[2], True),
    ("clause_guarantee", "HUG 보증보험 가입이 불가한 경우 본 계약은 무효로 하고 계약금을 반환한다.", True),
    ("clause_guarantee", "임대인은 전세보증금반환보증 가입에 협조한다.", False),  # helps, but gives no money back
])  # fmt: skip
def test_protective_clauses(ctx: MakeContext, check: str, text: str, found: bool) -> None:
    checks = by_id(rules.check_clauses(ctx(contract(clauses=[Clause(text=text)]))))
    assert checks[check].status == ("ok" if found else "caution")


@pytest.mark.parametrize(("text", "status"), [
    ("임차인은 전입신고를 하지 않기로 한다.", "high"), ("확정일자는 받지 않는다.", "high"),
    ("임차인의 전입신고는 금지한다.", "high"),
    ("임차인은 전세보증금반환보증에 가입하지 않는다.", "caution"),
    ("보증금은 다음 임차인의 보증금을 받아 반환한다.", "caution"),
    *((good, "ok") for good in GOOD_CLAUSES),  # the protective clauses use the same words
    ("HUG 보증보험 가입이 불가한 경우 계약을 해제하고 계약금을 반환한다.", "ok"),
    ("임차인은 잔금일에 전입신고를 하고 확정일자를 받는다.", "ok"),
])  # fmt: skip
def test_harmful_clauses(ctx: MakeContext, text: str, status: str) -> None:
    assert by_id(rules.check_clauses(ctx(contract(clauses=[Clause(text=text)]))))["harmful_clause"].status == status


def test_mortgage_release_is_only_asked_for_when_there_is_a_mortgage(ctx: MakeContext) -> None:
    assert "clause_mortgage_release" not in by_id(rules.check_clauses(ctx(r=registry())))
    with_mortgage = registry(mortgages=[mortgage(50_000_000)])
    assert by_id(rules.check_clauses(ctx(r=with_mortgage)))["clause_mortgage_release"].status == "caution"
    c = contract(clauses=[Clause(text="잔금과 동시에 기존 근저당권을 전액 상환하고 말소한다.")])
    assert by_id(rules.check_clauses(ctx(c, with_mortgage)))["clause_mortgage_release"].status == "ok"


# --- overall -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("statuses", "overall"), [
    (["ok"] * 12 + ["high"], "high"), (["ok", "caution", "unknown"], "caution"), (["ok", "unknown"], "unknown"),
    (["ok", "ok"], "ok"), ([], "unknown"),
])  # fmt: skip
def test_overall_is_the_worst_never_an_average(statuses: list[Status], overall: str) -> None:
    assert rules.overall_status(statuses) == overall


def test_safe_contract_and_missing_registry(ctx: MakeContext) -> None:
    safe = rules.run_checks(ctx(r=registry()))
    assert rules.overall_status([c.status for c in safe]) == "ok", [(c.id, c.status) for c in safe]
    assert "보장하지는 않습니다" in rules.summary_text(safe).ko
    without = rules.run_checks(ctx())
    assert "registry_missing" in by_id(without)
    assert rules.overall_status([c.status for c in without]) == "unknown"


def test_checks_are_sorted_worst_first_and_complete(ctx: MakeContext) -> None:
    checks = rules.run_checks(ctx(contract(landlord="박영수", end_date=date(2028, 1, 14)), registry()))
    assert [c.status for c in checks] == sorted((c.status for c in checks), key=rules._ORDER.index)
    for check in checks:
        assert check.why.ko and check.why.en and check.action.ko and check.action.en and check.sources
    assert "위험 1건" in rules.summary_text(checks).ko


def test_checklist_is_complete() -> None:
    """Every check has texts for every status that a rule can give it, and only official links."""
    checklist = get_checklist()
    for id_, entry in checklist.checks.items():
        expected = {"unknown"} if id_ == "registry_missing" else (
            {"ok", "caution", "unknown"} if id_.startswith("clause_") else {"ok", "caution", "high", "unknown"})
        assert set(entry.action) == expected, id_
    assert all(s.url.startswith("https://") and ".kr/" in s.url + "/" for s in checklist.sources.values())


def test_valuation_note_for_missing_months(ctx: MakeContext) -> None:
    valuation = Valuation(status="ok", basis="nearby", estimated_value=600_000_000, incomplete=True)
    check = rules.check_jeonse_ratio(ctx(valuation=valuation))
    assert any(e.label.ko == "참고" for e in check.evidence)
