"""A fake embedding provider for offline tests (and integration tests that must not use quota)."""

import hashlib
import math
from collections.abc import Callable, Sequence

from core.llm.base import LLMProvider
from core.llm.catalog import ModelSpec
from core.llm.errors import RateLimitedError
from core.llm.gateway import GatewayPolicy, LLMGateway
from core.llm.types import EmbedTask
from tests.llm.fakes import FakeClock, make_gateway, ref


def fake_vector(text: str, dim: int) -> list[float]:
    """Deterministic, normalized vector from the text (same text = same vector)."""
    digest = hashlib.sha256(text.encode()).digest()
    raw = [digest[i % len(digest)] - 127.5 for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class FakeEmbedProvider(LLMProvider):
    """Records each embed call's batch size. `fail_from=N`: call N and later answer HTTP 429."""

    def __init__(self, *, fail_from: int | None = None, on_call: Callable[[], None] | None = None) -> None:
        self.name = "fake"
        self.fail_from = fail_from
        self.on_call = on_call
        self.batches: list[int] = []

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        self.batches.append(len(texts))
        if self.on_call:
            self.on_call()
        if self.fail_from is not None and len(self.batches) >= self.fail_from:
            raise RateLimitedError("quota exceeded", provider=self.name, model=model, status_code=429)
        return [fake_vector(t, dim) for t in texts]


def make_embed_gateway(
    provider: FakeEmbedProvider,
    *,
    model: str = "fake-embed",
    tpm: int | None = None,
    dim: int = 8,
    batch_size: int = 100,
) -> tuple[LLMGateway, FakeClock]:
    spec = ModelSpec(max_context_tokens=2048, supports_embeddings=True, tokens_per_minute=tpm)
    return make_gateway(
        {"fake": provider},
        [ref("fake", "chat")],
        embedding=ref("fake", model, spec),
        dim=dim,
        policy=GatewayPolicy(backoff_jitter_s=0, embed_batch_size=batch_size),
    )
