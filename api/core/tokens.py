"""Rough token counting, shared by chunking (chunk sizes) and the LLM gateway (rate budgets)."""

import math
import re

_HANGUL = re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]")  # syllables + jamo
_OTHER = re.compile(r"[^\s가-힣ᄀ-ᇿ㄰-㆏]")


def estimate_tokens(text: str) -> int:
    """Rough token count: 1 per Hangul syllable + 1 per 2 other visible characters.

    Calibrated with Gemini's tokenizer (gemini-embedding-001 count_tokens, 2026-12-07):
    Korean prose measured 1.38 chars/token, i.e. about one token per syllable, and this
    formula gives 914 vs 911 real tokens on sample.hwp. English is over-estimated
    (safe side), Markdown tables are under-estimated by about 25%.
    """
    hangul = len(_HANGUL.findall(text))
    other = len(_OTHER.findall(text))
    return math.ceil(hangul + other / 2)
