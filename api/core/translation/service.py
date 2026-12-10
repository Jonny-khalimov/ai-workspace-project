"""DocumentTranslator: ParsedDocument -> translated blocks, batch by batch.

For each batch (see batching.py):
  1. one "translate" call through the LLM gateway (JSON reply, every fallback fits the budget),
  2. automatic checks per item: shape (tables), numbers (numbers.py), glossary (glossary.py),
     article labels and list markers are fixed in code (structure.py),
  3. items that fail a check are sent again ONCE, with the reason; if the numbers still don't
     match, the block is kept but FLAGGED for review (highlighted in the side-by-side view),
  4. a batch whose call fails completely (all models busy) marks its blocks "failed": the job
     ends as "partial" and the user can press Retry (only failed/flagged blocks are redone).
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from core.ingestion.models import Block, ParsedDocument
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway
from core.translation.batching import Plan, chain_budget, make_plan, reply_tokens, units_from_blocks
from core.translation.glossary import Glossary
from core.translation.languages import TargetLanguage
from core.translation.models import BlockStatus, TranslatedBlock, TranslatedItem, TranslationBatch, TranslationUnit
from core.translation.numbers import missing_numbers
from core.translation.prompt import batch_messages, overhead_tokens
from core.translation.structure import (
    enforce_article_label,
    fit_shape,
    keep_list_marker,
    render_table,
    same_shape,
)

logger = logging.getLogger(__name__)

type Progress = Callable[[list[TranslatedBlock]], Awaitable[None]]


@dataclass(frozen=True)
class TranslationConfig:
    budget_ratio: float = 0.8
    max_items_per_batch: int = 40
    max_output_tokens: int = 3000  # per call: a long reply risks the per-call timeout
    temperature: float = 0.1
    budget_tokens: int | None = None  # override (tests); None = from the "translate" chain


@dataclass
class _Checked:
    """One unit after the checks."""

    unit: TranslationUnit
    text: str = ""  # tables: rendered Markdown
    rows: list[list[str]] = field(default_factory=list)
    missing_numbers: list[str] = field(default_factory=list)
    glossary_missing: list[str] = field(default_factory=list)
    shape_ok: bool = True
    answered: bool = True

    @property
    def ok(self) -> bool:
        return self.answered and self.shape_ok and not self.missing_numbers and not self.glossary_missing


class DocumentTranslator:
    def __init__(
        self, gateway: LLMGateway, language: TargetLanguage, glossary: Glossary, config: TranslationConfig | None = None
    ) -> None:
        self.gateway = gateway
        self.language = language
        self.glossary = glossary
        self.config = config or TranslationConfig()

    # ---- planning (also used for the "estimated calls" shown before starting) ----------------

    def budget(self) -> int:
        if self.config.budget_tokens is not None:
            return self.config.budget_tokens
        return chain_budget(self.gateway.chains["translate"], self.config.budget_ratio)

    def plan(self, blocks: Sequence[Block]) -> Plan:
        return make_plan(
            units_from_blocks(blocks),
            self.glossary,
            budget_tokens=self.budget(),
            overhead_tokens=overhead_tokens(self.language),
            max_items=self.config.max_items_per_batch,
            max_output_tokens=self.config.max_output_tokens,
        )

    def estimate_calls(self, document: ParsedDocument, only_orders: set[int] | None = None) -> int:
        blocks = [b for b in document.blocks if only_orders is None or b.order in only_orders]
        return self.plan(blocks).calls

    # ---- running ------------------------------------------------------------------------------

    async def translate(
        self, document: ParsedDocument, *, only_orders: set[int] | None = None, on_progress: Progress | None = None
    ) -> list[TranslatedBlock]:
        """Translate the blocks (all, or only `only_orders` for a retry). `on_progress` gets the
        blocks finished after each batch (a block split into parts is reported once complete)."""
        blocks = [b for b in document.blocks if only_orders is None or b.order in only_orders]
        plan = self.plan(blocks)
        parts: dict[int, list[TranslatedBlock]] = {}
        expected = {u.order: u.parts for u in plan.units}
        finished: list[TranslatedBlock] = []
        for batch in plan.batches:
            ready: list[TranslatedBlock] = []
            for unit, block in await self._translate_batch(batch):
                parts.setdefault(unit.order, []).append(block)
                if len(parts[unit.order]) == expected[unit.order]:
                    ready.append(merge_parts(parts.pop(unit.order)))
            finished += ready
            if on_progress is not None and ready:
                await on_progress(ready)
        return sorted(finished, key=lambda b: b.order)

    async def _translate_batch(self, units: list[TranslationUnit]) -> list[tuple[TranslationUnit, TranslatedBlock]]:
        try:
            first = await self._call(units)
        except LLMError as err:
            logger.warning("translate_batch_failed units=%d error=%s", len(units), type(err).__name__)
            return [(u, failed_block(u)) for u in units]
        checked = {u.uid: self.check(u, first.get(u.uid)) for u in units}
        retry = [checked[u.uid].unit for u in units if not checked[u.uid].ok]
        attempts = {u.uid: 1 for u in units}
        if retry:
            feedback = self.feedback([checked[u.uid] for u in retry])
            try:
                second = await self._call(retry, feedback)
                for unit in retry:
                    again = self.check(unit, second.get(unit.uid))
                    attempts[unit.uid] = 2
                    if again.answered and (again.ok or score(again) <= score(checked[unit.uid])):
                        checked[unit.uid] = again
            except LLMError as err:  # keep the first attempt; it gets flagged below
                logger.warning("translate_retry_failed units=%d error=%s", len(retry), type(err).__name__)
        return [(u, self.to_block(checked[u.uid], attempts[u.uid])) for u in units]

    async def _call(self, units: list[TranslationUnit], feedback: str = "") -> dict[int, TranslatedItem]:
        messages = batch_messages(units, self.language, self.glossary, feedback)
        result = await self.gateway.generate_json(
            messages, TranslationBatch, task="translate", temperature=self.config.temperature,
            max_tokens=reply_tokens(units),
        )
        return {item.id: item for item in result.data.items}

    # ---- checks -------------------------------------------------------------------------------

    def check(self, unit: TranslationUnit, item: TranslatedItem | None) -> _Checked:
        if item is None or (not item.text.strip() and not item.rows):
            return _Checked(unit=unit, answered=False)
        if unit.is_table:
            rows = [[" ".join(c.split()) for c in row] for row in item.rows]
            shape_ok = same_shape(unit.rows, rows)
            rows = rows if shape_ok else fit_shape(unit.rows, rows)
            translated = "\n".join(" | ".join(r) for r in rows)
            return _Checked(
                unit=unit, text=render_table(rows), rows=rows, shape_ok=shape_ok,
                missing_numbers=missing_numbers(unit.source_text, translated, self.language),
                glossary_missing=self.glossary.missing(unit.source_text, translated),
            )
        text = item.text.strip()
        if unit.part == 0:
            text = enforce_article_label(unit.text, text, self.language)
        if unit.type == "list":
            text = keep_list_marker(unit.text, text)
        return _Checked(
            unit=unit, text=text,
            missing_numbers=missing_numbers(unit.text, text, self.language),
            glossary_missing=self.glossary.missing(unit.text, text),
        )

    @staticmethod
    def feedback(failed: Sequence[_Checked]) -> str:
        lines = ["Your previous translation of these items had problems. Translate them again and fix:"]
        for c in failed:
            problems = []
            if not c.answered:
                problems.append("the item was missing in your reply")
            if not c.shape_ok:
                problems.append(f"the table must have exactly {len(c.unit.rows)} rows with the same cells per row")
            if c.missing_numbers:
                problems.append("these numbers are missing (write them as digits): " + ", ".join(c.missing_numbers))
            if c.glossary_missing:
                problems.append("use the glossary translation for: " + ", ".join(c.glossary_missing))
            lines.append(f"- id {c.unit.uid}: " + "; ".join(problems))
        return "\n".join(lines)

    @staticmethod
    def to_block(c: _Checked, attempts: int) -> TranslatedBlock:
        if not c.answered:
            return failed_block(c.unit, attempts)
        # Numbers and table shape are what make a translation wrong: those are flagged for review.
        # A glossary miss only triggered the retry (the meaning can still be right).
        status: BlockStatus = "flagged" if c.missing_numbers or not c.shape_ok else "done"
        return TranslatedBlock(
            order=c.unit.order, type=c.unit.type, text=c.text, status=status,
            missing_numbers=c.missing_numbers, glossary_missing=c.glossary_missing, attempts=attempts,
        )


def score(c: _Checked) -> int:
    """Lower is better (used to keep the better of two attempts)."""
    return 10 * len(c.missing_numbers) + (5 if not c.shape_ok else 0) + len(c.glossary_missing)


def failed_block(unit: TranslationUnit, attempts: int = 1) -> TranslatedBlock:
    return TranslatedBlock(order=unit.order, type=unit.type, text="", status="failed", attempts=attempts)


def merge_parts(parts: list[TranslatedBlock]) -> TranslatedBlock:
    """Join the parts of a split block back into one (tables: rows appended; text: joined)."""
    if len(parts) == 1:
        return parts[0]
    first = parts[0]
    if any(p.status == "failed" for p in parts):
        return first.model_copy(update={"text": "", "status": "failed"})
    if first.type == "table":
        lines = first.text.splitlines()
        for p in parts[1:]:
            # A later part is rendered as its own small table: its first line is a BODY row, the
            # second is a separator to drop.
            part_lines = p.text.splitlines()
            lines += part_lines[:1] + part_lines[2:]
        text = "\n".join(lines)
    else:
        text = " ".join(p.text for p in parts)
    flagged = any(p.status == "flagged" for p in parts)
    return first.model_copy(update={
        "text": text,
        "status": "flagged" if flagged else "done",
        "missing_numbers": sorted({n for p in parts for n in p.missing_numbers}),
        "glossary_missing": sorted({g for p in parts for g in p.glossary_missing}),
        "attempts": max(p.attempts for p in parts),
    })
