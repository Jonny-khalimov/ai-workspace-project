"""Data shapes shared by the gateway, providers and callers."""

from typing import Any, Literal

from pydantic import BaseModel, Field

type Role = Literal["system", "user", "assistant", "tool"]
type Task = Literal["answer", "fast", "json", "vision", "rerank", "agent", "guard", "translate"]
type EmbedTask = Literal["document", "query"]


class ImageInput(BaseModel):
    data: bytes
    mime_type: str = "image/png"


class ToolSpec(BaseModel):
    """A provider-neutral tool definition: what the model may call (Step 10)."""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema of the arguments (an "object")


class ToolCall(BaseModel):
    """One tool call the model asked for, normalized across providers."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Gemini 3 "thought signature": must be sent back with the call in the next turn.
    # Base64 text (not bytes) so it can be stored in the JSON checkpoint.
    signature: str | None = None


class ChatMessage(BaseModel):
    """role="tool" = the result of the tool call `tool_call_id` (named `name`).
    An assistant message may carry `tool_calls` instead of (or next to) text."""

    role: Role
    content: str
    images: list[ImageInput] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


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


class ToolCompletion(Completion):
    """A provider's answer to a tool-calling request: text and/or tool calls."""

    tool_calls: list[ToolCall] = Field(default_factory=list)


class ToolResponse(LLMResponse):
    tool_calls: list[ToolCall] = Field(default_factory=list)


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


class ClassifyResult(BaseModel):
    """A classifier's verdict for one text (Step 11: Prompt Guard)."""

    score: float  # 0-1, e.g. the probability that the text is a prompt injection
    provider: str
    model: str
    latency_ms: int


class JSONResult[T: BaseModel](BaseModel):
    data: T
    response: LLMResponse


class EmbeddingResult(BaseModel):
    vectors: list[list[float]]
    # Saved with every chunk later (chunks.metadata), so a model change is detectable.
    model: str
    dim: int
