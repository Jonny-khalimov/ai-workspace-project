"""Batching: as many blocks per call as fit the token budget of the "translate" task chain.

The budget is the SMALLEST per-minute (or context) limit of the whole chain times a ratio, so
every fallback model can take any batch (today: Groq's 8K TPM * 0.8 = 6,400 tokens, although
flash-lite would take 250K). Each batch must fit:

    system prompt + glossary lines + the JSON items  +  the reply (max_tokens)  <=  budget

The reply is estimated from the source: English needs fewer tokens than Korean syllables, but
JSON quoting and our safe-side estimate for Latin text (2 chars = 1 token) make 1.6x a safe bet.
A block that alone is bigger than a batch is split (tables by rows, text by sentences).
"""

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from core.ingestion.models import Block
from core.llm.chains import ModelRef
from core.tokens import estimate_tokens
from core.translation.glossary import Glossary
from core.translation.models import TranslationUnit
from core.translation.structure import parse_table

OUTPUT_RATIO = 1.6
OUTPUT_MARGIN = 64
_SENTENCE_END = re.compile(r"(?<=[.!?。다])\s+")


def chain_budget(chain: Sequence[ModelRef], ratio: float) -> int:
    """Tokens (prompt + reply) one call may use so that EVERY model of the chain can take it."""
    limits = [min(r.spec.tokens_per_minute or r.spec.max_context_tokens, r.spec.max_context_tokens) for r in chain]
    return int(min(limits) * ratio) if limits else 0


def item_json(unit: TranslationUnit) -> dict[str, object]:
    if unit.is_table:
        return {"id": unit.uid, "type": "table", "rows": unit.rows}
    return {"id": unit.uid, "type": unit.type, "text": unit.text}


def input_tokens(unit: TranslationUnit) -> int:
    return estimate_tokens(json.dumps(item_json(unit), ensure_ascii=False))


def output_tokens(unit: TranslationUnit) -> int:
    return math.ceil(input_tokens(unit) * OUTPUT_RATIO)


def glossary_tokens(unit: TranslationUnit, glossary: Glossary) -> int:
    return estimate_tokens(glossary.prompt_lines(glossary.find(unit.source_text)))


def cost(unit: TranslationUnit, glossary: Glossary) -> int:
    """What one unit adds to a batch (its glossary lines are counted per unit: safe side)."""
    return input_tokens(unit) + output_tokens(unit) + glossary_tokens(unit, glossary)


def units_from_blocks(blocks: Sequence[Block]) -> list[TranslationUnit]:
    units: list[TranslationUnit] = []
    for block in blocks:
        if not block.text.strip():
            continue
        if block.type == "table":
            rows = parse_table(block.text)
            if rows:
                units.append(TranslationUnit(uid=len(units), order=block.order, type="table", rows=rows))
                continue
        units.append(TranslationUnit(uid=len(units), order=block.order, type=block.type, text=block.text))
    return units


def split_unit(unit: TranslationUnit, max_cost: int, glossary: Glossary) -> list[TranslationUnit]:
    """Split a unit that does not fit one batch into parts that each fit (uids reassigned later)."""
    if cost(unit, glossary) <= max_cost:
        return [unit]
    def make(content: list[str] | list[list[str]]) -> TranslationUnit:
        if unit.is_table:
            return unit.model_copy(update={"rows": content})
        return unit.model_copy(update={"text": " ".join(str(c) for c in content)})

    # Table: one row per piece. Text: one sentence per piece (or fixed-size slices of one huge sentence).
    pieces: list[list[str]] | list[str]
    if unit.is_table:
        pieces = list(unit.rows)
    else:
        pieces = [s for s in _SENTENCE_END.split(unit.text) if s.strip()] or [unit.text]
        if len(pieces) == 1:
            size = max(50, len(unit.text) // (math.ceil(cost(unit, glossary) / max_cost) + 1))
            pieces = [unit.text[i : i + size] for i in range(0, len(unit.text), size)]
    groups: list[TranslationUnit] = []
    current: list = []  # type: ignore[type-arg]
    for piece in pieces:
        if current and cost(make([*current, piece]), glossary) > max_cost:
            groups.append(make(current))
            current = []
        current.append(piece)
    if current:
        groups.append(make(current))
    return [g.model_copy(update={"part": i, "parts": len(groups)}) for i, g in enumerate(groups)]


@dataclass(frozen=True)
class Plan:
    batches: list[list[TranslationUnit]]
    budget_tokens: int
    overhead_tokens: int

    @property
    def calls(self) -> int:
        return len(self.batches)

    @property
    def units(self) -> list[TranslationUnit]:
        return [u for batch in self.batches for u in batch]


def make_plan(
    units: Sequence[TranslationUnit],
    glossary: Glossary,
    *,
    budget_tokens: int,
    overhead_tokens: int,
    max_items: int = 40,
    max_output_tokens: int = 8192,
) -> Plan:
    """Greedy batching in document order. Every batch: overhead + sum(cost) <= budget, at most
    `max_items` items and at most `max_output_tokens` of estimated reply."""
    room = budget_tokens - overhead_tokens
    if room <= 0:
        raise ValueError(f"Token budget {budget_tokens} is smaller than the prompt overhead {overhead_tokens}.")
    max_cost = min(room, max_output_tokens + max_output_tokens // 2)
    split = [part for unit in units for part in split_unit(unit, max_cost, glossary)]
    split = [u.model_copy(update={"uid": i}) for i, u in enumerate(split)]
    batches: list[list[TranslationUnit]] = []
    current: list[TranslationUnit] = []
    used = out = 0
    for unit in split:
        c, o = cost(unit, glossary), output_tokens(unit)
        if current and (used + c > room or len(current) >= max_items or out + o > max_output_tokens):
            batches.append(current)
            current, used, out = [], 0, 0
        current.append(unit)
        used, out = used + c, out + o
    if current:
        batches.append(current)
    return Plan(batches=batches, budget_tokens=budget_tokens, overhead_tokens=overhead_tokens)


def reply_tokens(batch: Sequence[TranslationUnit]) -> int:
    """max_tokens for one call."""
    return sum(output_tokens(u) for u in batch) + OUTPUT_MARGIN
