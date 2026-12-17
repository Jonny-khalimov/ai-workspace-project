"""Task chains: for each kind of task, the ordered list of models to try."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import get_args

from core.llm.catalog import ModelSpec, get_spec, is_lite
from core.llm.errors import LLMConfigError
from core.llm.types import Task

GEMINI = "gemini"
GROQ = "groq"
OPENROUTER = "openrouter"

TASKS: tuple[Task, ...] = get_args(Task.__value__)
# Tasks that may have an empty chain: the app works without them (degrades gracefully).
OPTIONAL_TASKS: frozenset[Task] = frozenset({"guard", "stt"})


@dataclass(frozen=True)
class ModelRef:
    """One concrete model at one provider, e.g. groq:openai/gpt-oss-120b."""

    provider: str
    model: str
    spec: ModelSpec

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"


def _dedupe(refs: list[ModelRef]) -> list[ModelRef]:
    seen: set[str] = set()
    result: list[ModelRef] = []
    for ref in refs:
        if ref.key not in seen:
            seen.add(ref.key)
            result.append(ref)
    return result


def build_chains(
    models: Mapping[str, Sequence[str]],
    guard: Mapping[str, Sequence[str]] | None = None,
    stt: Mapping[str, Sequence[str]] | None = None,
) -> dict[Task, list[ModelRef]]:
    """Build chains from the ENABLED providers' model lists (order = priority).

    answer: GEMINI[0] -> GROQ[0] -> rest of GEMINI -> rest of GROQ -> OPENROUTER
    fast:   GROQ[last] -> Gemini lite models -> GROQ[0] -> OPENROUTER
    json:   GEMINI[0] -> GROQ[0] -> rest of GEMINI
    vision: GEMINI only
    rerank: Gemini lite models -> GROQ -> rest of GEMINI
            (one big prompt with ~15 passages: start where tokens-per-minute is large,
            250K on flash-lite vs 8K on Groq; the best flash model is the last resort
            because its daily quota is tiny)
    agent:  Gemini lite models -> GROQ -> rest of GEMINI, tool-capable models only
            (one agent task = several calls with growing prompts: lite models have
            15 RPM / 250K TPM; flash has only 20 requests per DAY, so it is last)
    translate: Gemini lite models -> GROQ -> rest of GEMINI (Feature 2: document translation).
            Many batch calls per document with big prompts: flash-lite has 250K TPM and 500 RPD,
            Groq only 8K TPM, and flash has 20 requests per DAY, so it is the last resort.
            JSON-capable models only (every batch is a structured JSON reply).
    guard:  the `guard` models (classifiers like Prompt Guard), in their own list. A classifier
            is NEVER part of a chat chain (it returns a score, not an answer), even if its id
            ends up in GROQ_MODEL by mistake; and a chat model is never used as the guard.
    stt:    the `stt` models (Groq Whisper, Feature 3), also in their own list: audio in, text out.
    minutes: the same order as translate, for the same reason (several big JSON calls per meeting).
    diarize: the strongest Gemini model FIRST. Compared on one recording with 3 voices: 3.8-flash had
            15 of 15 lines right, 3.5-flash-lite 10, 3.1-flash-lite 8. It needs minutes instead of
            seconds and has 20 requests per day, but this is one background call per hour of audio.
            With audio attached, only models that can listen are used (Gemini).
    vision_extract: read the pages of a document into JSON (Feature 4). Vision AND JSON models only:
            lite first (500 requests per day), flash last (20 per day). No Groq model sees images.
    lease:  the same order as translate: the public lease page must not use up flash's 20 requests.
    career: the same order again, for the career page and the HR tool (Feature 5).
    """

    def refs(provider: str) -> list[ModelRef]:
        found = [ModelRef(provider, m, get_spec(m)) for m in models.get(provider, [])]
        return [r for r in found if not r.spec.classifier and not r.spec.speech_to_text]

    def special(models: Mapping[str, Sequence[str]] | None, *, stt: bool) -> list[ModelRef]:
        found = [ModelRef(p, m, get_spec(m)) for p, ids in (models or {}).items() for m in ids]
        return [r for r in found if (r.spec.speech_to_text if stt else r.spec.classifier)]

    gemini, groq, openrouter = refs(GEMINI), refs(GROQ), refs(OPENROUTER)
    big_json = [
        r
        for r in [r for r in gemini if is_lite(r.model)] + groq + [r for r in gemini if not is_lite(r.model)]
        if r.spec.supports_json
    ]
    chains: dict[Task, list[ModelRef]] = {
        "answer": gemini[:1] + groq[:1] + gemini[1:] + groq[1:] + openrouter,
        "fast": groq[-1:] + [r for r in gemini if is_lite(r.model)] + groq[:1] + openrouter,
        "json": gemini[:1] + groq[:1] + gemini[1:],
        "vision": list(gemini),
        "rerank": [r for r in gemini if is_lite(r.model)] + groq + [r for r in gemini if not is_lite(r.model)],
        "agent": [
            r
            for r in [r for r in gemini if is_lite(r.model)] + groq + [r for r in gemini if not is_lite(r.model)]
            + openrouter
            if r.spec.supports_tools
        ],
        "translate": big_json,
        "diarize": [r for r in gemini if not is_lite(r.model) and r.spec.supports_json] + big_json,
        "minutes": big_json,
        "vision_extract": [r for r in big_json if r.spec.supports_vision],
        "lease": big_json,
        "career": big_json,
        "guard": special(guard, stt=False),
        "stt": special(stt, stt=True),
    }
    return {task: _dedupe(chain) for task, chain in chains.items()}


def validate_chains(chains: Mapping[Task, Sequence[ModelRef]], providers: Sequence[str]) -> None:
    """Fail at startup (not at the first user request) if the config is broken."""
    for task in TASKS:
        chain = chains.get(task, [])
        if not chain and task in OPTIONAL_TASKS:
            continue
        if not chain:
            raise LLMConfigError(
                f"Task chain '{task}' is empty. Check the API keys and model lists "
                "(GEMINI_API_KEY / GEMINI_MODEL, GROQ_API_KEY / GROQ_MODEL) in api/.env."
            )
        for ref in chain:
            if ref.provider not in providers:
                raise LLMConfigError(
                    f"Task chain '{task}' uses unknown provider '{ref.provider}'. Known: {sorted(providers)}"
                )
