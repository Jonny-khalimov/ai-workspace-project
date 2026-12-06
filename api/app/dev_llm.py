"""Local-only developer endpoints for the LLM gateway.

Mounted only when ENVIRONMENT=local, and still require a logged-in user.
"""

import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.auth import CurrentUser, get_current_user
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway, get_llm_gateway
from core.llm.types import ChatMessage, Task

router = APIRouter(prefix="/dev/llm", tags=["dev"])


class StreamRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=20_000)
    task: Task = "answer"
    max_tokens: int | None = Field(default=None, gt=0, le=8192)


def _sse(event: str, data: dict[str, Any]) -> str:
    """One Server-Sent Event: `event:` line, `data:` line, blank line."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/stream")
async def stream_llm(
    body: StreamRequest,
    _user: Annotated[CurrentUser, Depends(get_current_user)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
) -> StreamingResponse:
    async def events() -> AsyncIterator[str]:
        try:
            async for chunk in gateway.stream(
                [ChatMessage(role="user", content=body.prompt)], task=body.task, max_tokens=body.max_tokens
            ):
                if chunk.done:
                    yield _sse("done", chunk.model_dump(exclude={"text", "done"}))
                else:
                    yield _sse("token", {"text": chunk.text})
        except LLMError as err:
            # Headers are already sent (200), so errors travel as an SSE event.
            yield _sse("error", {"type": type(err).__name__, "message": str(err)[:500]})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/providers")
def llm_providers(
    _user: Annotated[CurrentUser, Depends(get_current_user)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
) -> dict[str, Any]:
    return gateway.status()
