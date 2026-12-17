"""The lease checker without HTTP: pages -> facts -> report. Holds the clients and the settings."""

import logging
import secrets
from collections.abc import Callable
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from apps.lease import extraction
from apps.lease.checklist import get_checklist
from apps.lease.explain import explain
from apps.lease.fake_market import FakeMarket
from apps.lease.market import Market, PublicDataMarket
from apps.lease.rules import CheckContext, Thresholds, overall_status, run_checks, summary_text
from apps.lease.schemas import CheckRequest, ContractFacts, NextStep, RegistryFacts, Report, SignedReport, Source
from apps.lease.valuation import value_home
from core.db import DbPool
from core.ingestion.errors import FileLimitError
from core.ingestion.images import check_image, clean_images
from core.ingestion.isolation import run_isolated
from core.llm.gateway import LLMGateway
from core.observability.page_events import PageEvents
from core.security.guard import GuardConfig, GuardScanner
from core.security.pii import mask_document_ids
from core.security.signing import Signer
from core.security.turnstile import FakeVerifier, TurnstileVerifier, Verifier

logger = logging.getLogger(__name__)
MB = 1024 * 1024
SEOUL = ZoneInfo("Asia/Seoul")


def today_in_korea() -> date:
    return datetime.now(SEOUL).date()


def _key(value: object) -> str | None:
    return value.get_secret_value() if value is not None else None  # type: ignore[attr-defined,no-any-return]


def masked[T: ContractFacts | RegistryFacts](facts: T) -> T:
    """The form is free text: somebody may type a phone number into it. Mask it like the pictures."""
    def walk(value: object) -> object:
        if isinstance(value, str):
            return mask_document_ids(value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        return {k: walk(v) for k, v in value.items()} if isinstance(value, dict) else value

    return type(facts).model_validate(walk(facts.model_dump()))  # type: ignore[return-value]


class LeaseService:
    def __init__(self, settings: Settings, gateway: LLMGateway, pool: DbPool, *,
                 market: Market | None = None, verifier: Verifier | None = None,
                 today: Callable[[], date] = today_in_korea) -> None:
        self.settings, self.gateway = settings, gateway
        self.today = today
        self.events = PageEvents(pool, "lease_events")
        self.checklist = get_checklist()
        fake = settings.llm_mode == "fake"
        secret = _key(settings.turnstile_secret_key)
        self.signer = Signer.from_secret(None if fake else secret, settings.lease_session_hours * 3600, b"ai-workspace/lease/v1")
        # None = real mode without a secret key: the page answers "not configured" instead of being open to bots.
        self.verifier: Verifier | None = verifier or (
            FakeVerifier() if fake else TurnstileVerifier(secret, "lease") if secret else None
        )
        self.market: Market = market or (
            FakeMarket(self.events.data_call) if fake
            else PublicDataMarket(_key(settings.juso_confm_key), _key(settings.data_go_kr_service_key),
                                  self.events.data_call, cache_ttl_s=settings.lease_market_cache_hours * 3600)
        )  # fmt: skip

    async def aclose(self) -> None:
        await self.market.aclose()
        if self.verifier:
            await self.verifier.aclose()

    # --- pictures ---

    def check_pages(self, contract: list[bytes], registry: list[bytes]) -> None:
        """Cheap checks, before anything is counted or decoded. Raises an IngestionError."""
        s = self.settings
        if not contract:
            raise FileLimitError("Upload at least one page of the contract.")
        if len(contract) > s.lease_max_contract_pages or len(registry) > s.lease_max_registry_pages:
            raise FileLimitError(f"Too many pages (contract: max {s.lease_max_contract_pages}, "
                                 f"registry: max {s.lease_max_registry_pages}).")
        self.check_images([*contract, *registry])

    def check_images(self, images: list[bytes]) -> None:
        s = self.settings
        if sum(len(i) for i in images) > s.lease_max_total_mb * MB:
            raise FileLimitError(f"The pages are too large together (max {s.lease_max_total_mb} MB).")
        for image in images:
            check_image(image, max_bytes=s.lease_max_image_mb * MB, max_pixels=s.lease_max_image_megapixels * 1_000_000)

    async def clean(self, images: list[bytes]) -> list[bytes]:
        s = self.settings
        result: list[bytes] = await run_isolated(
            clean_images, images, timeout_s=s.parse_timeout_s, memory_mb=s.parse_memory_mb, max_workers=s.parse_max_workers
        )
        return result

    async def extract(self, contract: list[bytes], registry: list[bytes]) -> extraction.Extracted:
        s = self.settings
        images = await self.clean([*contract, *registry])
        scanner = GuardScanner(self.gateway, GuardConfig(
            threshold=s.injection_threshold, window_tokens=s.injection_window_tokens,
            concurrency=s.injection_scan_concurrency, max_wait_s=10.0,  # somebody is waiting for the page
        )) if s.injection_guard_enabled else None  # fmt: skip
        return await extraction.extract(self.gateway, scanner, images[: len(contract)], images[len(contract) :])

    # --- report ---

    async def report(self, request: CheckRequest) -> SignedReport:
        contract = masked(request.contract)
        registry = masked(request.registry) if request.registry else None
        s, today = self.settings, self.today()
        valuation = await value_home(self.market, contract, today=today, months=s.lease_market_months)
        checks = run_checks(CheckContext(
            contract=contract, contract_meta=request.contract_meta, registry=registry,
            registry_meta=request.registry_meta, valuation=valuation, today=today, checklist=self.checklist,
            thresholds=Thresholds(s.lease_caution_ratio, s.lease_high_ratio, s.lease_registry_max_age_days),
        ))  # fmt: skip
        summary, texts = await explain(self.gateway, checks)
        for check in checks:
            check.explanation = texts.get(check.id)
        used = {i for c in checks for i in c.sources} | {i for n in self.checklist.next_steps for i in n.sources}
        report = Report(
            id=secrets.token_hex(8), created_at=datetime.now(UTC), overall=overall_status([c.status for c in checks]),
            summary=summary or summary_text(checks), by_ai=bool(summary or texts), disclaimer=self.checklist.disclaimer,
            checks=checks, valuation=valuation, contract=contract, contract_meta=request.contract_meta,
            registry=registry, registry_meta=request.registry_meta,
            sources=[Source(id=i, title=e.title, url=e.url) for i, e in self.checklist.sources.items() if i in used],
            sources_reviewed_on=self.checklist.reviewed_on,
            next_steps=[NextStep(text=n.text, sources=n.sources) for n in self.checklist.next_steps],
            injection_flagged=any(c.flagged for c in contract.clauses),
        )  # fmt: skip
        # Sign what the browser will send back: the JSON after one round trip.
        report = Report.model_validate_json(report.model_dump_json())
        return SignedReport(report=report, signature=self.signer.sign_report(report))
