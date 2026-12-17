"""Builds the engine's tools from the settings. Used by both doors (/career and /hiring)."""

import httpx

from app.config import Settings
from core.career.matching import Weights
from core.career.portfolio.fake_web import fake_github, fake_resolver, fake_web
from core.career.portfolio.sources import GitHub, PortfolioLimits, PortfolioReader
from core.ingestion.safety import ParseLimits
from core.llm.gateway import LLMGateway
from core.security.guard import GuardConfig, GuardScanner
from core.security.safe_fetch import FetchLimits, SafeFetcher


class CareerEngine:
    def __init__(self, settings: Settings, gateway: LLMGateway) -> None:
        s = self.settings = settings
        self.gateway = gateway
        self.weights = Weights(s.career_weight_required, s.career_weight_preferred, s.career_weight_experience,
                               s.career_weight_education, s.career_listed_only_score)
        self.parse_limits = ParseLimits.from_settings(s)
        limits = FetchLimits(max_bytes=s.portfolio_fetch_max_kb * 1024, timeout_s=s.portfolio_fetch_timeout_s)
        if s.llm_mode == "fake":  # CI and E2E: no network at all
            self.github = GitHub(transport=httpx.MockTransport(fake_github))
            self.fetcher = SafeFetcher(limits, resolver=fake_resolver, transport=httpx.MockTransport(fake_web))
        else:
            self.github = GitHub(s.github_token.get_secret_value() if s.github_token else None)
            self.fetcher = SafeFetcher(limits)
        self.portfolio_limits = PortfolioLimits(repos=s.portfolio_max_repos, sites=s.portfolio_max_sites, site_pages=s.portfolio_max_site_pages,
                                                pdf_pages=s.portfolio_max_pdf_pages)

    def scanner(self) -> GuardScanner | None:
        s = self.settings
        if not s.injection_guard_enabled:
            return None
        return GuardScanner(self.gateway, GuardConfig(threshold=s.injection_threshold, window_tokens=s.injection_window_tokens,
                                                      concurrency=s.injection_scan_concurrency, max_wait_s=15.0))

    def portfolio_reader(self, scanner: GuardScanner | None) -> PortfolioReader:
        return PortfolioReader(self.github, self.fetcher, scanner, self.portfolio_limits)

    async def aclose(self) -> None:
        await self.github.aclose()
        await self.fetcher.aclose()
