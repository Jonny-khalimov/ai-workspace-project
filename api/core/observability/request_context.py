"""Request IDs and safe logging.

Every request gets an id (the client's X-Request-ID if it is sane, else a new one). It is
kept in a ContextVar, so every log line written while handling the request (also in
background tasks started by it) and every Langfuse trace carries the same id. A user who
reports "error, request id 7f3a…" can be matched to the full server log in seconds.

`setup_logging()` installs one filter on the root handler that
  1. adds `request_id` to every record, and
  2. masks personal data (emails, phones, 주민등록번호, cards, tokens) in the final message.
"""

import logging
import re
import uuid
from contextvars import ContextVar

from core.security.pii import mask_pii

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
_VALID_ID = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [req=%(request_id)s] %(message)s"


def new_request_id(incoming: str | None = None) -> str:
    """Use the client's id only if it is short and plain (it ends up in logs)."""
    if incoming and _VALID_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex


def set_request_id(request_id: str | None) -> object:
    return _request_id.set(request_id)


def reset_request_id(token: object) -> None:
    _request_id.reset(token)  # type: ignore[arg-type]


def get_request_id() -> str | None:
    return _request_id.get()


class SafeLogFilter(logging.Filter):
    """Adds request_id and masks PII in the formatted message (and in the exception text)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id() or "-"
        if record.name == "uvicorn.access":
            return True  # its formatter needs record.args; it logs only method, path and status
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001  (a broken format string must not lose the log line)
            message = str(record.msg)
        masked = mask_pii(message)
        if masked != message:
            record.msg, record.args = masked, None
        if record.exc_info and not record.exc_text:
            # Format the traceback now so we can mask it (exception messages may contain data).
            record.exc_text = mask_pii(logging.Formatter().formatException(record.exc_info))
        return True


def setup_logging(level: int = logging.INFO) -> None:
    """Root logger: one stream handler with the request id in the format and the PII filter."""
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "_ai_workspace", False) for h in root.handlers):
        handler = logging.StreamHandler()
        handler._ai_workspace = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    for handler in root.handlers:
        if not any(isinstance(f, SafeLogFilter) for f in handler.filters):
            handler.addFilter(SafeLogFilter())
    # uvicorn's own handlers (access log, errors) get the same filter.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, SafeLogFilter) for f in handler.filters):
                handler.addFilter(SafeLogFilter())
