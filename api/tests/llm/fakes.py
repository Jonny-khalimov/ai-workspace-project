"""Fake provider + fake clock so gateway logic is tested offline and instantly."""

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from datetime import date

from pydantic import BaseModel

from core.llm.base import LLMProvider
from core.llm.catalog import ModelSpec
from core.llm.chains import ModelRef
from core.llm.errors import NotSupported
from core.llm.gateway import GatewayPolicy, LLMGateway
from core.llm.types import ChatMessage, Completion, EmbedTask, Task

# An outcome is either text to return or an exception to raise.
# The special text HANG makes the call never answer (to test timeouts).
type Outcome = str | Exception
HANG = "__hang__"


class FakeProvider(LLMProvider):
    """Returns scripted outcomes per model, in order; then repeats the last one."""

    def __init__(self, name: str, script: dict[str, list[Outcome]] | None = None, dim: int = 8) -> None:
        self.name = name
        self.script = script or {}
        self.calls: list[str] = []
        self.dim = dim

    async def _next(self, model: str) -> str:
        self.calls.append(model)
        outcomes = self.script.get(model, ["ok"])
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == HANG:
            await asyncio.sleep(3600)  # real sleep; the gateway's timeout cancels it
        return outcome

    async def generate(self, model: str, messages: Sequence[ChatMessage], **_: object) -> Completion:  # type: ignore[override]
        return Completion(text=await self._next(model), tokens_in=10, tokens_out=5)

    async def generate_json(  # type: ignore[override]
        self, model: str, messages: Sequence[ChatMessage], schema: type[BaseModel], **_: object
    ) -> Completion:
        return Completion(text=await self._next(model), tokens_in=10, tokens_out=5)

    async def stream(self, model: str, messages: Sequence[ChatMessage], **_: object) -> AsyncIterator[Completion]:  # type: ignore[override]
        text = await self._next(model)
        for word in text.split():
            yield Completion(text=word + " ")
        yield Completion(tokens_in=10, tokens_out=len(text.split()))

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        self.calls.append(f"{model}:{task}:{len(texts)}")
        if model == "no-embed":
            raise NotSupported("no embeddings")
        return [[1.0] + [0.0] * (dim - 1) for _ in texts]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


SPEC = ModelSpec(max_context_tokens=1000, supports_json=True, supports_vision=False)


def ref(provider: str, model: str, spec: ModelSpec = SPEC) -> ModelRef:
    return ModelRef(provider, model, spec)


def make_gateway(
    providers: dict[str, LLMProvider],
    chain: list[ModelRef],
    *,
    clock: FakeClock | None = None,
    policy: GatewayPolicy | None = None,
    embedding: ModelRef | None = None,
    dim: int = 8,
    real_time: bool = False,
) -> tuple[LLMGateway, FakeClock]:
    """Fake clock by default (instant tests). `real_time=True` for timeout/deadline tests,
    because asyncio timeouts run on the real clock."""
    clock = clock or FakeClock()
    tasks: tuple[Task, ...] = ("answer", "fast", "json", "vision", "rerank", "agent", "translate", "diarize", "minutes",
                               "vision_extract", "lease", "career")
    gateway = LLMGateway(
        providers=providers,
        chains={task: chain for task in tasks},
        embedding=embedding,
        embedding_dim=dim,
        policy=policy or GatewayPolicy(backoff_jitter_s=0),
        clock=time.monotonic if real_time else clock,
        sleep=asyncio.sleep if real_time else clock.sleep,
        today=lambda provider: date(2026, 12, 6),
    )
    return gateway, clock
