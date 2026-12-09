"""Relaying an async stream of ChatEvents as Server-Sent Events, with Stop support.

Used by POST /chat and by the agent approval endpoints.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator

from core.observability.prometheus import SSE_ACTIVE
from core.rag.service import ChatEvent

logger = logging.getLogger(__name__)


def sse(event: ChatEvent) -> str:
    """One Server-Sent Event. `data` is always one line of JSON."""
    return f"event: {event.event}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


# Running answer tasks. asyncio only keeps weak references to tasks, so we hold them here.
_running: set[asyncio.Task[None]] = set()


async def events_until_disconnect(events: AsyncIterator[ChatEvent]) -> AsyncIterator[str]:
    """Run `events` in its own task and relay them as SSE text.

    When the client disconnects, Starlette cancels the response; this generator's `finally`
    then cancels the producer task, which raises CancelledError inside the answer service at
    whatever it is waiting for (usually the next LLM token), and it saves a "stopped" answer.
    """
    queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for event in events:
                queue.put_nowait(event)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(produce())
    _running.add(task)
    task.add_done_callback(_running.discard)
    SSE_ACTIVE.inc()
    try:
        while (event := await queue.get()) is not None:
            yield sse(event)
    finally:
        SSE_ACTIVE.dec()
        if not task.done():
            logger.info("chat_client_disconnected cancelling the answer")
            task.cancel()
