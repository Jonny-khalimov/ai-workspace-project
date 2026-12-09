"""Tracing for LLM calls: Langfuse when keys exist, otherwise a no-op.

Privacy: we send metadata (task, model, tokens, latency, cost, errors) and the
prompt SIZE, never the prompt or answer text and never keys.
"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import Settings
from core.observability.request_context import get_request_id
from core.security.pii import mask_value

logger = logging.getLogger(__name__)


@dataclass
class CallTrace:
    """Everything we record about one gateway call (which may try several models)."""

    task: str
    operation: str  # generate | stream | json | embed
    input_chars: int
    provider: str | None = None
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0
    retries: int = 0
    fallback_used: bool = False
    attempted: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    ok: bool = True
    stopped: bool = False  # the user pressed Stop during a stream (Step 13)
    attempts: int = 0  # model requests made so far by this gateway call
    attempt_started: float | None = None  # clock time when the latest attempt started (not logged)

    def as_dict(self) -> dict[str, Any]:
        data = self.__dict__.copy()
        data.pop("attempt_started", None)
        return data


def _is_stop(exc: BaseException | None) -> bool:
    """Stop button / closed tab: the stream is closed (GeneratorExit) or its task cancelled."""
    return isinstance(exc, (GeneratorExit, asyncio.CancelledError))


class TraceSpan(Protocol):
    def finish(self, trace: CallTrace) -> None: ...


class StageSpan(Protocol):
    trace_id: str | None  # the Langfuse trace this stage belongs to (None when tracing is off)

    def update(self, **metadata: Any) -> None:
        """Attach metadata (counts, models, flags; never user text) to the stage."""
        ...


class Tracer(Protocol):
    enabled: bool

    def start(self, trace: CallTrace) -> TraceSpan:
        """Called when a gateway call begins; `finish` is called when it ends."""
        ...

    def stage(self, name: str) -> AbstractContextManager[StageSpan]:
        """A span around one pipeline stage (e.g. search.rerank). LLM calls made inside
        it show up as its children in Langfuse."""
        ...

    def score(self, trace_id: str, name: str, value: float, comment: str | None = None) -> None:
        """Attach a score (e.g. user feedback 1 / -1) to a trace."""
        ...

    def flush(self) -> None: ...


class _NoopStage:
    trace_id: str | None = None

    def update(self, **metadata: Any) -> None:
        pass


@contextmanager
def _noop_stage() -> Iterator[StageSpan]:
    yield _NoopStage()


class _NoopSpan:
    def finish(self, trace: CallTrace) -> None:
        pass


class NoopTracer:
    enabled = False

    def start(self, trace: CallTrace) -> TraceSpan:
        return _NoopSpan()

    def stage(self, name: str) -> AbstractContextManager[StageSpan]:
        return _noop_stage()

    def score(self, trace_id: str, name: str, value: float, comment: str | None = None) -> None:
        pass

    def flush(self) -> None:
        pass


class _LangfuseStage:
    def __init__(self, observation: Any) -> None:
        self._observation = observation
        self.metadata: dict[str, Any] = {}
        self.trace_id: str | None = getattr(observation, "trace_id", None)

    def update(self, **metadata: Any) -> None:
        self.metadata.update(metadata)


class _LangfuseSpan:
    def __init__(self, observation: Any) -> None:
        self._observation = observation

    def finish(self, trace: CallTrace) -> None:
        if self._observation is None:
            return
        try:
            self._observation.update(
                model=trace.model,
                usage_details={"input": trace.tokens_in, "output": trace.tokens_out},
                cost_details={"total": trace.estimated_cost_usd},
                metadata={
                    "task": trace.task,
                    "provider": trace.provider,
                    "latency_ms": trace.latency_ms,
                    "retries": trace.retries,
                    "fallback_used": trace.fallback_used,
                    "attempted": trace.attempted,
                    "errors": mask_value(trace.errors),
                    "request_id": get_request_id(),  # the same id as in the API logs and error message
                    "status": "stopped" if trace.stopped else ("ok" if trace.ok else "error"),
                },
                level="WARNING" if trace.stopped else ("DEFAULT" if trace.ok else "ERROR"),
                status_message="stopped" if trace.stopped else (mask_value("; ".join(trace.errors)[:500]) or None),
            )
            self._observation.end()
        except Exception:  # noqa: BLE001  (tracing must never break a request)
            logger.warning("langfuse_trace_failed", exc_info=True)


class LangfuseTracer:
    enabled = True

    def __init__(self, public_key: str, secret_key: str, host: str | None) -> None:
        from langfuse import Langfuse  # imported lazily: not needed when tracing is off

        self._client = Langfuse(public_key=public_key, secret_key=secret_key, base_url=host)

    def start(self, trace: CallTrace) -> TraceSpan:
        try:
            observation = self._client.start_observation(
                name=f"llm.{trace.operation}.{trace.task}",
                as_type="generation",
                input={"input_chars": trace.input_chars},  # size only, never the prompt
            )
        except Exception:  # noqa: BLE001
            logger.warning("langfuse_trace_failed", exc_info=True)
            observation = None
        return _LangfuseSpan(observation)

    @contextmanager
    def stage(self, name: str) -> Iterator[StageSpan]:
        try:
            # "current" = LLM calls started inside this block become children of this span.
            manager = self._client.start_as_current_observation(name=name, as_type="span")
            observation = manager.__enter__()
        except Exception:  # noqa: BLE001  (tracing must never break a request)
            logger.warning("langfuse_trace_failed", exc_info=True)
            yield _NoopStage()
            return
        stage = _LangfuseStage(observation)
        error: BaseException | None = None
        try:
            yield stage
        except BaseException as exc:
            error = exc
            raise
        finally:
            try:
                stopped = _is_stop(error)
                if stopped:
                    stage.metadata["status"] = "stopped"
                observation.update(
                    metadata={**mask_value(stage.metadata), "request_id": get_request_id()},
                    level="WARNING" if stopped else ("ERROR" if error else "DEFAULT"),
                    status_message="stopped" if stopped else (f"{type(error).__name__}" if error else None),
                )
                manager.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                logger.warning("langfuse_trace_failed", exc_info=True)

    def score(self, trace_id: str, name: str, value: float, comment: str | None = None) -> None:
        try:
            self._client.create_score(name=name, value=value, trace_id=trace_id, comment=comment, data_type="NUMERIC")
        except Exception:  # noqa: BLE001  (tracing must never break a request)
            logger.warning("langfuse_score_failed", exc_info=True)

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception:  # noqa: BLE001
            logger.warning("langfuse_flush_failed", exc_info=True)


def create_tracer(settings: Settings) -> Tracer:
    """Langfuse if both keys are set, otherwise no-op."""
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        return LangfuseTracer(
            settings.langfuse_public_key.get_secret_value(),
            settings.langfuse_secret_key.get_secret_value(),
            settings.langfuse_host,
        )
    return NoopTracer()
