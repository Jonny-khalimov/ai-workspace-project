"""What each model can do and its free-tier limits. This is configuration, not logic.

Adding a model = add one entry here (or rely on the conservative default) and
put its ID in the env var.

Free-tier limits from AI Studio, checked 2026-12-06 (updated 2026-12-09). Google may change them.
  CONFIRMED (AI Studio table):
    gemini-3.8-flash       RPM 5    TPM 250,000  RPD 20
    gemini-3.5-flash-lite  RPM 15   TPM 250,000  RPD 500
    gemini-3.1-flash-lite  RPM 15   TPM 250,000
    gemini-embedding-001   RPM 100  TPM 30,000
    gemini-embedding-2     RPM 100  TPM 30,000   (listed as "Gemini Embedding 2")
  GUESSES (blank in AI Studio; conservative, adjust when known):
    gemini-3.1-flash-lite  RPD 200
    gemini-embedding-001   RPD 1000
    gemini-embedding-2     RPD 1000 (same as gemini-embedding-001)
Groq limits: Groq docs + the `x-ratelimit-limit-*` headers our key receives
  (RPM 30, TPM 8,000, RPD 1,000, 200K tokens/day).
Context windows: the provider's model-list API.
Speech-to-text (Groq Whisper, Feature 3): Groq docs, Free plan, checked 2026-12-15, and the
  `x-ratelimit-limit-requests: 100` header our key receives. Per model: RPM 10, RPD 100,
  1,800 audio seconds per HOUR, 7,200 audio seconds per DAY, 25 MB per file.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    max_context_tokens: int
    supports_json: bool = False
    supports_tools: bool = False
    supports_vision: bool = False
    supports_embeddings: bool = False
    supports_audio: bool = False  # can listen to a recording inside a chat prompt (Gemini)
    # Speech-to-text (Whisper): audio in, segments out. Never used for chat tasks.
    speech_to_text: bool = False
    # A classifier (e.g. Prompt Guard) returns a score, not text: never used for chat tasks.
    classifier: bool = False
    # Free-tier limits. None = no limit we know of.
    rpm: int | None = None
    tokens_per_minute: int | None = None
    requests_per_day: int | None = None
    tokens_per_day: int | None = None
    audio_seconds_per_hour: int | None = None
    audio_seconds_per_day: int | None = None


MODEL_CATALOG: dict[str, ModelSpec] = {
    # --- Gemini (google-genai) ---
    "gemini-3.8-flash": ModelSpec(
        max_context_tokens=1_048_576,
        supports_json=True,
        supports_tools=True,
        supports_vision=True,
        supports_audio=True,
        rpm=5,
        tokens_per_minute=250_000,
        requests_per_day=20,
    ),
    "gemini-3.5-flash-lite": ModelSpec(
        max_context_tokens=1_048_576,
        supports_json=True,
        supports_tools=True,
        supports_vision=True,
        supports_audio=True,
        rpm=15,
        tokens_per_minute=250_000,
        requests_per_day=500,
    ),
    "gemini-3.1-flash-lite": ModelSpec(
        max_context_tokens=1_048_576,
        supports_json=True,
        supports_tools=True,
        supports_vision=True,
        supports_audio=True,
        rpm=15,
        tokens_per_minute=250_000,
        requests_per_day=200,  # GUESS
    ),
    "gemini-embedding-001": ModelSpec(
        max_context_tokens=2048,
        supports_embeddings=True,
        rpm=100,
        tokens_per_minute=30_000,
        requests_per_day=1000,  # GUESS
    ),
    # Step 12: compared against gemini-embedding-001 in the evaluation (768 dims, like 001).
    # Context window: kept at 001's 2,048 tokens to be safe (our chunks are far smaller).
    "gemini-embedding-2": ModelSpec(
        max_context_tokens=2048,
        supports_embeddings=True,
        rpm=100,
        tokens_per_minute=30_000,
        requests_per_day=1000,  # GUESS (same as gemini-embedding-001)
    ),
    # --- Groq (OpenAI-compatible) ---
    "openai/gpt-oss-120b": ModelSpec(
        max_context_tokens=131_072,
        supports_json=True,
        supports_tools=True,
        rpm=30,
        tokens_per_minute=8_000,
        requests_per_day=1000,
        tokens_per_day=200_000,
    ),
    "qwen/qwen3.8-27b": ModelSpec(
        max_context_tokens=131_072,
        supports_json=True,
        supports_tools=True,
        rpm=30,
        tokens_per_minute=8_000,
        requests_per_day=1000,
        tokens_per_day=200_000,
    ),
    # --- Groq: Llama Prompt Guard 2 (classifier). One text per request, max 512 tokens;
    # the reply is the injection probability as text, e.g. "0.9993". Limits from the
    # x-ratelimit-* headers our key receives (checked 2026-12-08): 14,400 RPD, 15,000 TPM.
    "meta-llama/llama-prompt-guard-2-86m": ModelSpec(
        max_context_tokens=512,
        classifier=True,
        rpm=30,
        tokens_per_minute=15_000,
        requests_per_day=14_400,
        tokens_per_day=500_000,
    ),
    "meta-llama/llama-prompt-guard-2-22m": ModelSpec(
        max_context_tokens=512,
        classifier=True,
        rpm=30,
        tokens_per_minute=15_000,
        requests_per_day=14_400,
        tokens_per_day=500_000,
    ),
    # --- Groq: Whisper (speech-to-text, Feature 3) ---
    "whisper-large-v3": ModelSpec(
        max_context_tokens=448,
        speech_to_text=True,
        rpm=10,
        requests_per_day=100,
        audio_seconds_per_hour=1_800,
        audio_seconds_per_day=7_200,
    ),
    "whisper-large-v3-turbo": ModelSpec(
        max_context_tokens=448,
        speech_to_text=True,
        rpm=10,
        requests_per_day=100,
        audio_seconds_per_hour=1_800,
        audio_seconds_per_day=7_200,
    ),
    # --- Step 14: the offline FakeProvider (LLM_MODE=fake). No limits: it never calls a network.
    # Context kept at 128K so prompt budgets behave like a real model's.
    "fake-llm": ModelSpec(max_context_tokens=131_072, supports_json=True, supports_tools=True, supports_vision=True,
                          supports_audio=True),
    "fake-whisper": ModelSpec(max_context_tokens=448, speech_to_text=True),
    "fake-guard": ModelSpec(max_context_tokens=512, classifier=True),
    "fake-embedding": ModelSpec(max_context_tokens=2048, supports_embeddings=True),
}

# Used for model IDs we have no entry for (e.g. a new OpenRouter model): be careful.
DEFAULT_SPEC = ModelSpec(max_context_tokens=32_000, rpm=10, tokens_per_minute=8_000, requests_per_day=200)


def get_spec(model: str) -> ModelSpec:
    return MODEL_CATALOG.get(model, DEFAULT_SPEC)


def is_lite(model: str) -> bool:
    """'Lite' models are cheaper/faster; the `fast` chain prefers them."""
    return "lite" in model
