"""Smoke test the LLM gateway against the real providers (uses your free-tier quota).

Run from api/:  uv run python scripts/llm_smoke.py
"""

import asyncio
import math
import sys
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow `import app`, `import core`

from app.config import get_settings  # noqa: E402
from core.llm.base import LLMProvider  # noqa: E402
from core.llm.errors import TransientError  # noqa: E402
from core.llm.gateway import LLMGateway, Needs  # noqa: E402
from core.llm.types import ChatMessage, Completion, EmbedTask, LLMResponse  # noqa: E402


class Person(BaseModel):
    name: str
    company: str
    role: str


class BrokenModel(LLMProvider):
    """Wraps a real provider and breaks ONE model, to demo fallback.

    mode="503":  the model always answers HTTP 503 (overloaded).
    mode="hang": the model never answers (like Gemini on a bad day).
    """

    def __init__(self, inner: LLMProvider, broken_model: str, mode: str) -> None:
        self.name = inner.name
        self._inner = inner
        self._broken = broken_model
        self._mode = mode

    async def _check(self, model: str) -> None:
        if model != self._broken:
            return
        if self._mode == "hang":
            await asyncio.sleep(3600)  # the gateway's timeout cancels this
        raise TransientError("simulated 503 for the demo", provider=self.name, model=model, status_code=503)

    async def generate(self, model: str, messages: Sequence[ChatMessage], **kw: object) -> Completion:  # type: ignore[override]
        await self._check(model)
        return await self._inner.generate(model, messages, **kw)  # type: ignore[arg-type]

    async def stream(self, model: str, messages: Sequence[ChatMessage], **kw: object) -> AsyncIterator[Completion]:  # type: ignore[override]
        await self._check(model)
        async for piece in self._inner.stream(model, messages, **kw):  # type: ignore[arg-type]
            yield piece

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        return await self._inner.embed(model, texts, task=task, dim=dim)


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def meta(r: LLMResponse) -> str:
    return (
        f"[{r.provider}:{r.model}] in={r.tokens_in} out={r.tokens_out} {r.latency_ms}ms "
        f"~${r.estimated_cost_usd:.6f} fallback={r.fallback_used}"
    )


def title(text: str) -> None:
    print(f"\n=== {text} ===")


async def main() -> None:
    gateway = LLMGateway.from_settings(get_settings())
    try:
        title("1. generate (Korean)")
        r = await gateway.generate([ChatMessage(role="user", content="연차휴가 제도를 한 문장으로 설명해줘")])
        print(r.text.strip())
        print(meta(r))

        title("2. stream")
        async for chunk in gateway.stream(
            [ChatMessage(role="user", content="회의록을 잘 쓰는 팁 3가지를 짧게 알려줘")]
        ):
            if chunk.done:
                print(f"\n[{chunk.provider}:{chunk.model}] in={chunk.tokens_in} out={chunk.tokens_out} "
                      f"{chunk.latency_ms}ms ~${chunk.estimated_cost_usd:.6f}")
            else:
                print(chunk.text, end="", flush=True)

        title("3. generate_json")
        result = await gateway.generate_json(
            [ChatMessage(role="user", content="다음 문장에서 이름, 회사, 직무를 추출해줘: "
                                               "김민지 씨는 카카오에서 백엔드 개발자로 일하고 있습니다.")],
            Person,
        )
        print(repr(result.data))
        print(meta(result.response))

        title("4. embed")
        sentences = ["연차휴가는 1년에 15일입니다.", "직원은 매년 15일의 유급휴가를 받습니다.", "서울의 날씨는 오늘 맑습니다."]
        emb = await gateway.embed(sentences, task="document")
        q = await gateway.embed(["휴가는 며칠인가요?"], task="query")
        print(f"model={emb.model} dim={emb.dim} vector length={len(emb.vectors[0])}")
        print(f"cos(휴가A, 휴가B)   = {cosine(emb.vectors[0], emb.vectors[1]):.3f}  (similar)")
        print(f"cos(휴가A, 날씨)    = {cosine(emb.vectors[0], emb.vectors[2]):.3f}  (different)")
        print(f"cos(query, 휴가A)   = {cosine(q.vectors[0], emb.vectors[0]):.3f}  (query vs document)")

        title("5. fallback demo")
        # Use the first model that is not resting (e.g. after a used-up daily quota).
        first = next(r for r in gateway.chains["answer"] if gateway._skip_reason(r, Needs()) is None)
        original = gateway.providers[first.provider]
        p = gateway.policy
        for mode, expected in [
            ("503", f"1 short retry (~{p.backoff_initial_s:.0f}s wait), then the next model"),
            ("hang", f"timeout after {p.timeout_s:.0f}s, NO retry, then the next model"),
        ]:
            print(f"[{mode}] {first.key} breaks -> expected: {expected}")
            gateway.providers[first.provider] = BrokenModel(original, first.model, mode)
            started = time.monotonic()
            try:
                r = await gateway.generate([ChatMessage(role="user", content="안녕하세요를 영어로 한 단어로 번역해줘")])
                print(f"      {r.text.strip()[:40]}")
                print(f"      {meta(r)}")
                print(f"      total time until the fallback answered: {time.monotonic() - started:.1f}s")
            finally:
                gateway.providers[first.provider] = original
                # Forget the simulated failures (circuit breaker) so the next demo/step starts clean.
                gateway._states.pop(first.key, None)

        title("5b. stream: first token must arrive within %ds" % gateway.policy.stream_first_token_timeout_s)
        gateway.providers[first.provider] = BrokenModel(original, first.model, "hang")
        started = time.monotonic()
        try:
            async for chunk in gateway.stream([ChatMessage(role="user", content="한국의 수도는? 한 단어로.")]):
                if chunk.done:
                    print(f"\n      [{chunk.provider}:{chunk.model}] fallback={chunk.fallback_used} "
                          f"first answer after {time.monotonic() - started:.1f}s total")
                else:
                    print(chunk.text, end="", flush=True)
        finally:
            gateway.providers[first.provider] = original
            gateway._states.pop(first.key, None)

        title("6. task chains")
        for task in ("answer", "fast", "json", "vision"):
            chain = " -> ".join(ref.key for ref in gateway.chains[task])
            print(f"{task:7s}: {chain}")
            if task == "json":
                res = await gateway.generate_json(
                    [ChatMessage(role="user", content="이름: 이준호, 회사: 네이버, 직무: 데이터 엔지니어")], Person
                )
                print(f"         answered by {res.response.provider}:{res.response.model}")
            else:
                r = await gateway.generate(
                    [ChatMessage(role="user", content="한국의 수도는? 한 단어로.")], task=task  # type: ignore[arg-type]
                )
                print(f"         answered by {r.provider}:{r.model} -> {r.text.strip()[:40]}")
    finally:
        await gateway.aclose()


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
