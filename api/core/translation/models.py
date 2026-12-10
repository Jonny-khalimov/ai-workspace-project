"""Data shapes of the translation pipeline."""

from typing import Literal

from pydantic import BaseModel, Field

from core.ingestion.models import BlockType

type BlockStatus = Literal["done", "flagged", "failed"]


class TranslationUnit(BaseModel):
    """One piece sent to the model. Usually a whole block; a block bigger than one batch is
    split into parts (table: groups of rows, text: groups of sentences) and merged afterwards."""

    uid: int  # the id the model sees in the JSON (unique within one document run)
    order: int  # the source block's order
    part: int = 0
    parts: int = 1
    type: BlockType
    text: str = ""  # heading / paragraph / list
    rows: list[list[str]] = Field(default_factory=list)  # table cells

    @property
    def is_table(self) -> bool:
        return self.type == "table"

    @property
    def source_text(self) -> str:
        """What number protection and the glossary read."""
        return "\n".join(" | ".join(r) for r in self.rows) if self.is_table else self.text


class TranslatedBlock(BaseModel):
    """One translated block, stored in document_translations.blocks (same `order` as the source)."""

    order: int
    type: BlockType
    text: str  # tables: a Markdown table with the source's rows and columns
    status: BlockStatus
    missing_numbers: list[str] = Field(default_factory=list)  # flagged: numbers not found
    glossary_missing: list[str] = Field(default_factory=list)  # glossary terms not used
    attempts: int = 1


# ---- the model's JSON reply ------------------------------------------------------------------


class TranslatedItem(BaseModel):
    id: int
    text: str = ""
    rows: list[list[str]] = Field(default_factory=list)


class TranslationBatch(BaseModel):
    """Reply schema of one "translate" call: one item per input id."""

    items: list[TranslatedItem]
