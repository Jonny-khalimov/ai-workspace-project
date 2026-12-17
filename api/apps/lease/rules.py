"""The risk checks: plain Python, no LLM. Same facts in -> same result out, so every rule can be
tested and explained. The texts and legal sources come from data/checklist.json.

Status of a check:
    high     a serious warning sign: do not sign before it is cleared up
    caution  something to fix, to ask or to add to the contract
    unknown  we could not check it (a missing value, no data). Never shown as "ok".
    ok       the rule found nothing. It does NOT mean that the contract is safe.

Overall risk = the WORST check, never an average: nine good checks do not make up for a landlord
who does not own the home.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from apps.lease.checklist import Checklist
from apps.lease.money import ENCUMBRANCES, day, percent, won
from apps.lease.schemas import (
    Check,
    Clause,
    ContractFacts,
    Evidence,
    Meta,
    RegistryFacts,
    Status,
    Text,
    Valuation,
    ValuationStatus,
)

_ORDER: tuple[Status, ...] = ("high", "caution", "unknown", "ok")
SERIOUS = ("seizure", "provisional_seizure", "injunction", "trust", "auction", "provisional_registration",
           "tenant_registration")
MASKED_NAME = re.compile(r"[*○●□■]")


@dataclass(frozen=True)
class Thresholds:
    caution_ratio: float = 0.70
    high_ratio: float = 0.80
    registry_max_age_days: int = 30


@dataclass(frozen=True)
class CheckContext:
    contract: ContractFacts
    contract_meta: Meta
    registry: RegistryFacts | None
    registry_meta: Meta
    valuation: Valuation
    today: date
    thresholds: Thresholds
    checklist: Checklist


VALUATION_PROBLEMS: dict[ValuationStatus, Text] = {
    "no_address": Text(ko="주소가 없어 시세를 찾지 못했습니다.", en="There is no address, so we could not look up prices."),
    "address_not_found": Text(ko="주소를 찾지 못했습니다. 주소를 확인해 고쳐 주세요.",
                              en="The address was not found. Please check and correct it."),
    "address_ambiguous": Text(ko="이 주소로 여러 곳이 검색되었습니다. 번지까지 정확히 입력해 주세요.",
                              en="Several places match this address. Please enter the exact lot or street number."),
    "unsupported_type": Text(ko="건물 종류를 알 수 없거나 실거래가가 공개되지 않는 종류입니다.",
                             en="The building type is unknown, or its sale prices are not published."),
    "no_area": Text(ko="면적이 없어 비교할 거래를 찾지 못했습니다.",
                    en="Without the area we could not find sales to compare."),
    "no_deals": Text(ko="최근 12개월 동안 비교할 만한 매매가 없습니다. 빌라와 작은 건물에서는 흔한 일입니다.",
                     en="There was no comparable sale in the last 12 months. This is common for villas and small buildings."),
    "api_error": Text(ko="실거래가 서비스에서 자료를 받지 못했습니다. 잠시 후 다시 검사해 주세요.",
                      en="The public price service did not answer. Please run the check again later."),
    "api_quota": Text(ko="오늘 실거래가 조회 한도를 모두 사용했습니다. 내일 다시 검사해 주세요.",
                      en="Today's limit for price lookups is used up. Please run the check again tomorrow."),
}  # fmt: skip


def _t(ko: str, en: str) -> Text:
    return Text(ko=ko, en=en)


def _check(ctx: CheckContext, id_: str, status: Status, finding: Text, evidence: Sequence[Evidence] = ()) -> Check:
    entry = ctx.checklist.checks[id_]
    return Check(id=id_, group=entry.group, status=status, title=entry.title, finding=finding,
                 evidence=list(evidence)[:20], why=entry.why, action=entry.action[status], sources=entry.sources)


def _from_contract(ctx: CheckContext, field: str, label: Text, value: Text) -> Evidence:
    meta = ctx.contract_meta.get(field)
    return Evidence(label=label, value=value, source="contract", page=meta.page if meta else None)


def _from_registry(ctx: CheckContext, field: str, label: Text, value: Text) -> Evidence:
    meta = ctx.registry_meta.get(field)
    return Evidence(label=label, value=value, source="registry", page=meta.page if meta else None)


def _deposit(ctx: CheckContext) -> list[Evidence]:
    deposit = ctx.contract.deposit
    return [] if deposit is None else [_from_contract(ctx, "deposit", _t("보증금", "Deposit (보증금)"), won(deposit))]


def ratio_status(ratio: float, t: Thresholds) -> Literal["ok", "caution", "high"]:
    if ratio >= t.high_ratio:
        return "high"
    return "caution" if ratio >= t.caution_ratio else "ok"


def _value_evidence(valuation: Valuation) -> Evidence:
    assert valuation.estimated_value is not None
    basis = (_t("추정 매매가 (같은 건물의 실거래)", "Estimated price (sales in the same building)")
             if valuation.basis == "same_building"
             else _t("추정 매매가 (같은 동의 비슷한 면적)", "Estimated price (similar homes in the same dong)"))
    return Evidence(label=basis, value=won(valuation.estimated_value), source="market")


# --- price -------------------------------------------------------------------------------------


def check_jeonse_ratio(ctx: CheckContext) -> Check:
    deposit, valuation = ctx.contract.deposit, ctx.valuation
    if deposit is None:
        return _check(ctx, "jeonse_ratio", "unknown",
                      _t("보증금이 없어 계산할 수 없습니다.", "Without the deposit we cannot calculate the ratio."))
    if valuation.estimated_value is None:
        return _check(ctx, "jeonse_ratio", "unknown", VALUATION_PROBLEMS[valuation.status], _deposit(ctx))
    ratio = deposit / valuation.estimated_value
    status: Status = ratio_status(ratio, ctx.thresholds)
    shown = percent(ratio).ko
    finding = _t(f"보증금은 추정 매매가의 {shown}입니다.", f"The deposit is {shown} of the estimated price.")
    if ctx.contract.building_type == "detached" and status == "ok":
        # A 다가구 has many tenants and ONE price for the whole house: earlier deposits count too.
        status = "unknown"
        finding = _t(
            f"이 보증금만 보면 건물 추정 매매가의 {shown}입니다. 다가구주택이면 다른 세입자의 보증금도 더해야 하므로 판단할 수 없습니다.",
            f"This deposit alone is {shown} of the estimated price of the whole house. In a multi-household house (다가구) "
            "the deposits of the other tenants count too, so we cannot judge it.",
        )
    caution, high = percent(ctx.thresholds.caution_ratio).ko, percent(ctx.thresholds.high_ratio).ko
    evidence = [
        *_deposit(ctx), _value_evidence(valuation),
        Evidence(label=_t("전세가율", "Deposit-to-price ratio (전세가율)"), value=percent(ratio), source="calculation"),
        Evidence(label=_t("기준", "Limits"), source="calculation",
                 value=_t(f"{caution} 이상 주의, {high} 이상 위험", f"caution from {caution}, high risk from {high}")),
        Evidence(label=_t("비교한 거래 수", "Sales compared"), value=Text.same(str(valuation.deals_used)), source="market"),
    ]
    if valuation.incomplete:
        evidence.append(Evidence(label=_t("참고", "Note"), source="market",
                                 value=_t("일부 달의 자료를 받지 못했습니다.", "The data of some months could not be loaded.")))
    return _check(ctx, "jeonse_ratio", status, finding, evidence)


# --- registry ----------------------------------------------------------------------------------


def normalize_name(name: str) -> str:
    text = re.sub(r"주식회사|㈜|\(주\)", "", unicodedata.normalize("NFC", name))
    return re.sub(r"[\s().,\-·]", "", text).lower()


def check_owner(ctx: CheckContext, registry: RegistryFacts) -> Check:
    landlord, owners = ctx.contract.landlord, registry.owners
    evidence = []
    if landlord:
        evidence.append(_from_contract(ctx, "landlord", _t("계약서의 임대인", "Landlord in the contract (임대인)"), Text.same(landlord)))
    if owners:
        evidence.append(_from_registry(ctx, "owners", _t("등기부의 소유자", "Owner in the registry (소유자)"), Text.same(", ".join(owners))))
    # Shown so that the user notices an extract of another home.
    if ctx.contract.address:
        evidence.append(_from_contract(ctx, "address", _t("계약서의 주소", "Address in the contract"), Text.same(ctx.contract.address)))
    if registry.address:
        evidence.append(_from_registry(ctx, "address", _t("등기부의 주소", "Address in the registry"), Text.same(registry.address)))
    if not landlord or not owners or any(MASKED_NAME.search(n) for n in (landlord, *owners)):
        return _check(ctx, "owner", "unknown",
                      _t("임대인이나 소유자의 이름을 읽을 수 없어 비교하지 못했습니다.",
                         "We could not compare the names: the landlord or the owner is not readable."), evidence)
    if normalize_name(landlord) not in {normalize_name(o) for o in owners}:
        return _check(ctx, "owner", "high",
                      _t("계약서의 임대인이 등기부의 소유자와 다릅니다.",
                         "The landlord in the contract is not the owner in the registry."), evidence)
    if len(owners) > 1:
        return _check(ctx, "owner", "caution",
                      _t(f"소유자가 {len(owners)}명입니다 (공동소유).", f"The home has {len(owners)} owners (공동소유)."), evidence)
    return _check(ctx, "owner", "ok",
                  _t("계약서의 임대인과 등기부의 소유자 이름이 같습니다.",
                     "The landlord in the contract and the owner in the registry have the same name."), evidence)


def check_rights(ctx: CheckContext, registry: RegistryFacts) -> Check:
    active = [e for e in registry.encumbrances if not e.cancelled]
    evidence = [
        Evidence(label=ENCUMBRANCES[e.kind], source="registry", page=e.page,
                 value=day(e.registered_on) if e.registered_on else _t("날짜 확인 필요", "date not readable"))
        for e in active
    ]
    serious = [e for e in active if e.kind in SERIOUS]
    if serious:
        kinds = list(dict.fromkeys(e.kind for e in serious))
        return _check(ctx, "rights", "high",
                      _t(f"말소되지 않은 등기가 있습니다: {', '.join(ENCUMBRANCES[k].ko for k in kinds)}.",
                         f"There are active entries: {', '.join(ENCUMBRANCES[k].en for k in kinds)}."), evidence)
    if active:
        return _check(ctx, "rights", "caution",
                      _t("내용을 확인해야 하는 등기가 있습니다.", "There is an entry that needs a closer look."), evidence)
    return _check(ctx, "rights", "ok",
                  _t("말소되지 않은 압류·가압류·가처분·신탁·경매 등기를 찾지 못했습니다.",
                     "We found no active seizure (압류), injunction (가처분), trust (신탁) or auction (경매) entry."))


def check_mortgage(ctx: CheckContext, registry: RegistryFacts) -> Check:
    active = [m for m in registry.mortgages if not m.cancelled]
    if not active:
        return _check(ctx, "mortgage", "ok",
                      _t("말소되지 않은 근저당을 찾지 못했습니다.", "We found no active mortgage (근저당)."))
    evidence = [
        Evidence(label=_t("채권최고액", "Maximum claim (채권최고액)"), source="registry", page=m.page,
                 value=won(m.max_claim) if m.max_claim is not None else _t("금액 확인 필요", "amount not readable"))
        for m in active
    ]
    deposit, value = ctx.contract.deposit, ctx.valuation.estimated_value
    claims = [m.max_claim for m in active if m.max_claim is not None]
    total = sum(claims)
    if deposit is None or value is None or len(claims) < len(active):
        # Known numbers alone may already be too much; otherwise a mortgage is at least a caution.
        if deposit is None or value is None or ratio_status((total + deposit) / value, ctx.thresholds) != "high":
            return _check(ctx, "mortgage", "caution",
                          _t(f"말소되지 않은 근저당이 {len(active)}건 있지만, 금액이나 시세를 몰라 비율을 계산하지 못했습니다.",
                             f"Active mortgages (근저당): {len(active)}. We could not calculate the ratio because an amount "
                             "or the price of the home is missing."), [*evidence, *_deposit(ctx)])
    ratio = (total + deposit) / value
    shown = percent(ratio).ko
    # Even a small mortgage is paid before the tenant, so it is never just "ok".
    status: Status = "high" if ratio_status(ratio, ctx.thresholds) == "high" else "caution"
    evidence += [
        *_deposit(ctx), _value_evidence(ctx.valuation),
        Evidence(label=_t("(채권최고액 + 보증금) ÷ 매매가", "(Maximum claim + deposit) ÷ price"), value=percent(ratio), source="calculation"),
    ]
    return _check(ctx, "mortgage", status,
                  _t(f"근저당 채권최고액과 보증금의 합이 추정 매매가의 {shown}입니다.",
                     f"The mortgage (근저당) plus your deposit is {shown} of the estimated price."), evidence)


def check_registry_age(ctx: CheckContext, registry: RegistryFacts) -> Check:
    issued = registry.issue_date
    if issued is None or issued > ctx.today + timedelta(days=1):  # +1: the server may run in another time zone
        return _check(ctx, "registry_age", "unknown",
                      _t("등기부의 발급일을 확인할 수 없습니다.", "The issue date of the registry extract could not be checked."))
    age = max(0, (ctx.today - issued).days)
    evidence = [_from_registry(ctx, "issue_date", _t("발급일", "Issued on (발급일)"), day(issued))]
    status: Status = "caution" if age > ctx.thresholds.registry_max_age_days else "ok"
    return _check(ctx, "registry_age", status,
                  _t(f"등기부는 {age}일 전에 발급되었습니다.", f"The extract was issued {age} days ago."), evidence)


# --- contract ----------------------------------------------------------------------------------


def add_years(start: date, years: int) -> date:
    try:
        return start.replace(year=start.year + years)
    except ValueError:  # 29 February
        return start.replace(year=start.year + years, month=3, day=1)


def check_term(ctx: CheckContext) -> Check:
    start, end = ctx.contract.start_date, ctx.contract.end_date
    if start is None or end is None:
        return _check(ctx, "term", "unknown",
                      _t("계약 시작일이나 종료일이 없습니다.", "The start or end date is missing."))
    evidence = [_from_contract(ctx, "start_date", _t("시작일", "Start"), day(start)),
                _from_contract(ctx, "end_date", _t("종료일", "End"), day(end))]
    if end <= start:
        return _check(ctx, "term", "caution",
                      _t("종료일이 시작일보다 빠릅니다. 날짜를 확인하세요.", "The end date is before the start date. Check the dates."), evidence)
    # Contracts end either on the same date ("3.1 - 3.1") or on the day before ("3.1 - 2.28").
    if end + timedelta(days=1) >= add_years(start, 2):
        return _check(ctx, "term", "ok", _t("계약 기간이 2년 이상입니다.", "The term is at least 2 years."), evidence)
    if end + timedelta(days=1) < add_years(start, 1):
        return _check(ctx, "term", "caution",
                      _t("계약 기간이 1년보다 짧습니다.", "The term is shorter than 1 year."), evidence)
    return _check(ctx, "term", "caution",
                  _t("계약 기간이 2년보다 짧습니다.", "The term is shorter than 2 years."), evidence)


def check_amounts(ctx: CheckContext) -> Check:
    c = ctx.contract
    parts = [("down_payment", _t("계약금", "Down payment (계약금)"), c.down_payment),
             ("interim_payment", _t("중도금", "Interim payment (중도금)"), c.interim_payment),
             ("balance", _t("잔금", "Balance (잔금)"), c.balance)]  # fmt: skip
    evidence = _deposit(ctx) + [_from_contract(ctx, f, label, won(v)) for f, label, v in parts if v is not None]
    if c.deposit is None or c.down_payment is None or c.balance is None:
        return _check(ctx, "amounts", "unknown",
                      _t("보증금, 계약금 또는 잔금이 없어 확인하지 못했습니다.",
                         "The deposit, the down payment or the balance is missing."), evidence)
    total = sum(v or 0 for _, _, v in parts)
    if total == c.deposit:
        return _check(ctx, "amounts", "ok",
                      _t("지급 금액의 합이 보증금과 같습니다.", "The payments add up to the deposit."), evidence)
    gap = won(abs(total - c.deposit))
    evidence.append(Evidence(label=_t("지급 금액의 합", "Sum of the payments"), value=won(total), source="calculation"))
    return _check(ctx, "amounts", "caution",
                  _t(f"지급 금액의 합이 보증금과 {gap.ko} 차이가 납니다.",
                     f"The payments and the deposit differ by {gap.en}."), evidence)


def check_schedule(ctx: CheckContext) -> Check:
    c = ctx.contract
    dates = [("down_payment_date", _t("계약금 지급일", "Down payment on"), c.down_payment_date),
             ("interim_date", _t("중도금 지급일", "Interim payment on"), c.interim_date),
             ("balance_date", _t("잔금 지급일", "Balance on (잔금일)"), c.balance_date),
             ("start_date", _t("입주일 (계약 시작일)", "Move-in date (start of the lease)"), c.start_date)]  # fmt: skip
    evidence = [_from_contract(ctx, f, label, day(v)) for f, label, v in dates if v is not None]
    if c.balance_date is None or c.start_date is None:
        return _check(ctx, "schedule", "unknown",
                      _t("잔금일이나 입주일이 없습니다.", "The date of the balance or the move-in date is missing."), evidence)
    payments = [v for _, _, v in dates[:3] if v is not None]
    if payments != sorted(payments):
        return _check(ctx, "schedule", "caution",
                      _t("계약금, 중도금, 잔금의 날짜 순서가 맞지 않습니다.", "The payment dates are not in the usual order."), evidence)
    early = (c.start_date - c.balance_date).days
    if early > 0:
        return _check(ctx, "schedule", "caution",
                      _t(f"입주하기 {early}일 전에 잔금을 모두 내는 일정입니다.",
                         f"You would pay the whole balance {early} days before you can move in."), evidence)
    if early < 0:
        return _check(ctx, "schedule", "ok",
                      _t("잔금일이 입주일보다 늦습니다.", "The balance is due after the move-in date."), evidence)
    return _check(ctx, "schedule", "ok",
                  _t("잔금일과 입주일이 같은 날입니다.", "The balance is due on the move-in date."), evidence)


# --- special clauses ---------------------------------------------------------------------------


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text))


def _clause_evidence(number: int, clause: Clause) -> Evidence:
    short = clause.text if len(clause.text) <= 200 else clause.text[:199] + "…"
    english = clause.text_en or clause.text
    return Evidence(label=_t(f"특약 {number}", f"Clause {number} (특약)"), source="contract", page=clause.page,
                    value=_t(short, english if len(english) <= 400 else english[:399] + "…"))


def check_clauses(ctx: CheckContext) -> list[Check]:
    clauses = [(n, c, _normal(c.text)) for n, c in enumerate(ctx.contract.clauses, start=1)]
    harmful: list[tuple[Literal["caution", "high"], Text, Evidence]] = []
    for number, clause, text in clauses:
        for harm in ctx.checklist.harmful_rules:
            if harm.pattern.search(text):
                harmful.append((harm.status, harm.label, _clause_evidence(number, clause)))
                break
    checks: list[Check] = []
    if harmful:
        worst = overall_status([h[0] for h in harmful])
        labels = {h[1].ko: h[1] for h in harmful}.values()
        checks.append(_check(ctx, "harmful_clause", worst,
                             _t(". ".join(x.ko for x in labels) + ".", ". ".join(x.en for x in labels) + "."),
                             [h[2] for h in harmful]))
    elif clauses:
        checks.append(_check(ctx, "harmful_clause", "ok",
                             _t("전입신고·확정일자·보증 가입을 막는 특약을 찾지 못했습니다.",
                                "We found no clause against registering your address (전입신고), the fixed date stamp (확정일자) "
                                "or the guarantee.")))
    has_mortgage = ctx.registry is not None and any(not m.cancelled for m in ctx.registry.mortgages)
    for rule in ctx.checklist.clause_rules:
        if rule.when == "mortgage" and not has_mortgage:
            continue
        match = next(((n, c) for n, c, text in clauses if all(p.search(text) for p in rule.all_of)), None)
        if match:
            checks.append(_check(ctx, rule.check, "ok", _t(f"특약 {match[0]}에서 찾았습니다.", f"Found in clause {match[0]} (특약)."),
                                 [_clause_evidence(*match)]))
        else:
            checks.append(_check(ctx, rule.check, "caution",
                                 _t("특약사항에서 찾지 못했습니다.", "Not found in the special clauses (특약사항).")))
    return checks


# --- all together ------------------------------------------------------------------------------


def overall_status(statuses: Sequence[Status]) -> Status:
    """The worst one. No checks at all = we know nothing."""
    return min(statuses, key=_ORDER.index, default="unknown")


def run_checks(ctx: CheckContext) -> list[Check]:
    checks = [check_jeonse_ratio(ctx)]
    if ctx.registry is None:
        checks.append(_check(ctx, "registry_missing", "unknown",
                             _t("소유자와 근저당을 확인하지 못했습니다.", "We could not check the owner and the mortgages.")))
    else:
        checks += [check_owner(ctx, ctx.registry), check_rights(ctx, ctx.registry),
                   check_mortgage(ctx, ctx.registry), check_registry_age(ctx, ctx.registry)]
    checks += [check_term(ctx), check_amounts(ctx), check_schedule(ctx), *check_clauses(ctx)]
    return sorted(checks, key=lambda c: _ORDER.index(c.status))  # stable: keeps the order inside a status


def summary_text(checks: Sequence[Check]) -> Text:
    """The summary without an LLM: counts and the titles of the worst checks."""
    overall = overall_status([c.status for c in checks])
    count = {s: sum(c.status == s for c in checks) for s in _ORDER}
    worst = [c for c in checks if c.status == overall][:4]
    ko, en = ", ".join(c.title.ko for c in worst), "; ".join(c.title.en for c in worst)
    if overall == "high":
        return _t(f"위험 {count['high']}건, 주의 {count['caution']}건을 찾았습니다. 먼저 확인할 것: {ko}.",
                  f"We found {count['high']} high-risk and {count['caution']} caution items. Check these first: {en}.")
    if overall == "caution":
        return _t(f"큰 위험 신호는 찾지 못했지만 주의할 것이 {count['caution']}건 있습니다: {ko}.",
                  f"We found no high-risk item, but {count['caution']} items need your attention: {en}.")
    if overall == "unknown":
        return _t(f"확인하지 못한 항목이 {count['unknown']}건 있어 판단할 수 없습니다: {ko}.",
                  f"We could not check {count['unknown']} items, so we cannot give a result: {en}.")
    return _t("검사한 항목에서 위험 신호를 찾지 못했습니다. 이 결과가 안전을 보장하지는 않습니다.",
              "We found no warning sign in the items we checked. This does not guarantee that the contract is safe.")
