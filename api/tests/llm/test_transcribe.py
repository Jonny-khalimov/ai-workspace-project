"""Speech-to-text through the gateway: limits in SECONDS OF AUDIO, fallback, and "try again at"."""

import pytest

from core.llm.catalog import ModelSpec
from core.llm.errors import AllModelsFailedError, PermanentError
from core.llm.gateway import LLMGateway
from core.llm.types import AudioInput, SttCompletion, SttSegment
from tests.llm.fakes import FakeClock, FakeProvider, make_gateway, ref

pytestmark = pytest.mark.anyio
WHISPER = ModelSpec(max_context_tokens=448, speech_to_text=True, rpm=10, requests_per_day=100,
                    audio_seconds_per_hour=1800, audio_seconds_per_day=7200)
PIECE = AudioInput(data=b"x", mime_type="audio/flac", duration_s=600)


class SttProvider(FakeProvider):
    async def transcribe(self, model: str, audio: AudioInput, **_: object) -> SttCompletion:  # type: ignore[override]
        text = await self._next(model)
        return SttCompletion(text=text, segments=[SttSegment(start=0, end=1, text=text)], language="ko")


def stt_gateway(*models: str, script: dict[str, list[str | Exception]] | None = None) -> tuple[LLMGateway, FakeClock, SttProvider]:
    provider = SttProvider("fake", script)
    gateway, clock = make_gateway({"fake": provider}, [ref("fake", "llm")])
    gateway.chains["stt"] = [ref("fake", m, WHISPER) for m in models]
    return gateway, clock, provider


async def test_uses_the_second_model_when_the_first_is_out_of_audio_seconds() -> None:
    gateway, _, provider = stt_gateway("large", "turbo")
    for _ in range(6):
        result = await gateway.transcribe(PIECE, language="ko")
        assert result.audio_seconds == 600 and result.segments
    assert provider.calls == ["large"] * 3 + ["turbo"] * 3  # 1,800 s per hour each


async def test_says_how_long_to_wait_and_works_again_afterwards() -> None:
    gateway, clock, _ = stt_gateway("large")
    for _ in range(3):
        await gateway.transcribe(PIECE)
    with pytest.raises(AllModelsFailedError) as err:
        await gateway.transcribe(PIECE)
    wait = err.value.retry_after_s
    assert wait is not None and 0 < wait <= 3600
    clock.now += wait + 1
    assert (await gateway.transcribe(PIECE)).segments


async def test_a_real_error_is_not_a_reason_to_wait() -> None:
    gateway, _, _ = stt_gateway("large", script={"large": [PermanentError("broken", provider="fake", model="large")]})
    with pytest.raises(AllModelsFailedError) as err:
        await gateway.transcribe(PIECE)
    assert err.value.retry_after_s is None


async def test_without_a_model_the_error_is_clear() -> None:
    gateway, _, _ = stt_gateway()
    with pytest.raises(AllModelsFailedError, match="GROQ_API_KEY"):
        await gateway.transcribe(PIECE)
