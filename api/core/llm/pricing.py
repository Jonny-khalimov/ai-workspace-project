"""Estimated cost of a call if it ran on a PAID tier.

We only use free tiers, so we never pay this. It is shown so we can reason about
what the product would cost in production. All prices are ESTIMATES in USD per
1M tokens (checked 2026-12-06 on the provider pricing pages; prices change).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input_per_1m: float
    output_per_1m: float


PRICES: dict[str, Price] = {
    # Pricing page: $0.75 / $3.75 until 2026-12-31, then $1.50 / $7.50 from 2027-01-01.
    "gemini-3.8-flash": Price(0.75, 3.75),
    "gemini-3.5-flash-lite": Price(0.30, 2.50),
    "gemini-3.1-flash-lite": Price(0.25, 1.50),
    "gemini-embedding-001": Price(0.15, 0.0),
    "openai/gpt-oss-120b": Price(0.33, 0.71),
    "qwen/qwen3.8-27b": Price(0.80, 4.00),
}


# USD per hour of audio (Groq pricing page, checked 2026-12-15). A request is billed as at least 10 s.
AUDIO_PRICES_PER_HOUR: dict[str, float] = {"whisper-large-v3": 0.111, "whisper-large-v3-turbo": 0.04}
MIN_BILLED_AUDIO_S = 10.0


def estimate_audio_cost_usd(model: str, audio_seconds: float) -> float:
    if audio_seconds <= 0:
        return 0.0
    return round(max(audio_seconds, MIN_BILLED_AUDIO_S) / 3600 * AUDIO_PRICES_PER_HOUR.get(model, 0.0), 8)


def estimate_cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    """Unknown models cost 0. OpenRouter ':free' models cost 0 by definition."""
    if model.endswith(":free"):
        return 0.0
    price = PRICES.get(model)
    if price is None:
        return 0.0
    cost = tokens_in * price.input_per_1m / 1_000_000 + tokens_out * price.output_per_1m / 1_000_000
    return round(cost, 8)
