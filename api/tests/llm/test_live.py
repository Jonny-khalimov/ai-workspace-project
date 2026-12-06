"""Live tests against the real providers (use free-tier quota).

Run with:  uv run pytest -m live
Skipped automatically when the API keys are missing.
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from app.config import get_settings
from core.llm.chains import GEMINI, GROQ, OPENROUTER
from core.llm.errors import RateLimitedError, TransientError
from core.llm.gateway import LLMGateway
from core.llm.types import ChatMessage, Completion

pytestmark = [pytest.mark.live, pytest.mark.anyio]

settings = get_settings()
KEYS = {GEMINI: settings.gemini_api_key, GROQ: settings.groq_api_key, OPENROUTER: settings.openrouter_api_key}


async def retry_once_on_503(call: Callable[[], Awaitable[Completion]]) -> Completion:
    """Google sometimes answers 503 "high demand" for a few seconds. That is their
    temporary overload, not our bug, so try once more before failing the test.
    A bad key (401) or wrong model ID (404) still fails immediately."""
    try:
        return await call()
    except TransientError as err:
        if err.status_code != 503:
            raise
        await asyncio.sleep(5)
        return await call()


@pytest.fixture
async def gateway() -> LLMGateway:
    if not settings.gemini_api_key:
        pytest.skip("GEMINI_API_KEY not set")
    gw = LLMGateway.from_settings(settings)
    yield gw  # type: ignore[misc]
    await gw.aclose()


@pytest.mark.parametrize("provider", [GEMINI, GROQ, OPENROUTER])
async def test_generate_per_provider(gateway: LLMGateway, provider: str) -> None:
    if not KEYS[provider] or provider not in gateway.providers:
        pytest.skip(f"{provider} not enabled")
    # Try the provider's models in order. A model whose DAILY free quota is used up
    # (429 with a long Retry-After) is a quota situation, not a bug, so try the next one.
    models = [ref.model for ref in gateway.chains["answer"] if ref.provider == provider]
    quota_used_up: list[str] = []
    for model in models:
        try:
            completion = await retry_once_on_503(
                lambda model=model: gateway.providers[provider].generate(  # type: ignore[misc]
                    model, [ChatMessage(role="user", content="Reply with the single word: OK")]
                )
            )
        except RateLimitedError as err:
            if (err.retry_after_s or 0) < 3600:
                raise
            quota_used_up.append(model)
            continue
        assert completion.text.strip()
        assert completion.tokens_in > 0
        return
    pytest.skip(f"daily free quota used up for every {provider} model: {quota_used_up}")


async def test_embed_dim(gateway: LLMGateway) -> None:
    result = await gateway.embed(["연차휴가는 1년에 15일입니다."], task="document")
    assert len(result.vectors[0]) == settings.embedding_dim
    assert result.model == settings.gemini_embedding_model
    norm = sum(x * x for x in result.vectors[0]) ** 0.5
    assert norm == pytest.approx(1.0, abs=1e-6)
