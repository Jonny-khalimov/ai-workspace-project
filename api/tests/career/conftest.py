from collections.abc import AsyncIterator
from datetime import date

import pytest

from app.config import Settings
from core.career.engine import CareerEngine
from core.career.reading import prepare_resume, read_file
from core.career.schemas import Line
from core.ingestion.safety import ParseLimits
from core.llm.gateway import LLMGateway

TODAY = date(2026, 12, 17)


def settings(**changes: object) -> Settings:
    return Settings(_env_file=None, llm_mode="fake", **changes)  # type: ignore[call-arg, arg-type]


@pytest.fixture
async def engine() -> AsyncIterator[CareerEngine]:
    s = settings()
    built = CareerEngine(s, LLMGateway.from_settings(s))
    yield built
    await built.aclose()


async def lines_of(data: bytes, filename: str, *, blind: bool) -> list[Line]:
    resume, _ = await prepare_resume(await read_file(data, filename, ParseLimits()), None, blind=blind)
    return resume.lines


def line(n: int, text: str, section: str = "career") -> Line:
    return Line(n=n, text=text, section=section)  # type: ignore[arg-type]
