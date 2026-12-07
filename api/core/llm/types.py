"""Data shapes shared by the gateway, providers and callers."""

from typing import Literal

from pydantic import BaseModel, Field

type Role = Literal["system", "user", "assistant"]
type Task = Literal["answer", "fast", "json", "vision", "rerank"]
type EmbedTask = Literal["document", "query"]


class ImageInput(BaseModel):
    data: bytes
    mime_type: str = "image/png"


class ChatMessage(BaseModel):
    role: Role
    content: str
    images: list[ImageInput] = Field(default_factory=list)


class Completion(BaseModel):
    """What a provider returns. The gateway adds timing, cost and routing info.

    When streaming, providers yield text pieces with zero tokens, then one
    final piece with empty text and the token counts.
    """

    text: str = ""
    tokens_in: int = 0
    tokens_out: int = 0


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    # "What this would cost on a paid tier". We use free tiers, so this is an estimate.
    estimated_cost_usd: float
    fallback_used: bool  # True if the chain's first model did not answer


class StreamChunk(BaseModel):
    """One piece of a streamed answer. The final chunk has `done=True` and the usage."""

    text: str = ""
    provider: str
    model: str
    done: bool = False
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
    estimated_cost_usd: float | None = None
    fallback_used: bool = False


class JSONResult[T: BaseModel](BaseModel):
    data: T
    response: LLMResponse


class EmbeddingResult(BaseModel):
    vectors: list[list[float]]
    # Saved with every chunk later (chunks.metadata), so a model change is detectable.
    model: str
    dim: int
