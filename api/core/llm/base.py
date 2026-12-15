"""The provider interface. Every LLM vendor is wrapped in a class like this."""

from abc import ABC
from collections.abc import AsyncIterator, Sequence

from pydantic import BaseModel

from core.llm.errors import NotSupported
from core.llm.types import (
    AudioInput,
    ChatMessage,
    Completion,
    EmbedTask,
    SttCompletion,
    ToolCompletion,
    ToolSpec,
)


class LLMProvider(ABC):
    """One vendor (Gemini, Groq, ...). Stateless apart from its SDK client.

    Methods raise `NotSupported` by default; a provider overrides what it has.
    They raise the errors in `core.llm.errors` (never raw SDK exceptions), so the
    gateway can decide whether to retry, fall back or give up.
    """

    name: str

    async def generate(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        raise NotSupported(f"{self.name} does not support generate")

    def stream(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[Completion]:
        """Yield text pieces, then one final Completion with token counts."""
        raise NotSupported(f"{self.name} does not support stream")

    async def generate_json(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        """Return text that should be JSON for `schema`. The gateway validates it."""
        raise NotSupported(f"{self.name} does not support JSON output")

    async def generate_with_tools(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ToolCompletion:
        """Let the model answer with text OR ask for tool calls (normalized ToolCall list)."""
        raise NotSupported(f"{self.name} does not support tool calling")

    async def classify(self, model: str, text: str) -> Completion:
        """Run a classifier model on ONE text; `Completion.text` is its raw output (a score)."""
        raise NotSupported(f"{self.name} does not support classification")

    async def transcribe(
        self, model: str, audio: AudioInput, *, language: str | None = None
    ) -> SttCompletion:
        """Speech to text with segment timestamps."""
        raise NotSupported(f"{self.name} does not support speech-to-text")

    async def embed(
        self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int
    ) -> list[list[float]]:
        raise NotSupported(f"{self.name} does not support embeddings")

    async def aclose(self) -> None:  # noqa: B027  (optional hook: most providers have nothing to close)
        """Close network clients on shutdown."""
