"""Run file parsing in a separate PROCESS with a time limit and a memory limit.

Parsers are big C libraries (PyMuPDF, lxml) reading files from strangers. A malicious or broken
file can make them loop forever, eat all memory or even crash (segfault). In a thread that would
hang or kill the whole API. In a child process:
  - timeout  -> we kill the process; the document is "failed" with a friendly message,
  - memory   -> RLIMIT_AS where the OS enforces it (Linux, i.e. production containers), plus a
                watchdog thread that exits the child when its memory passes the budget (works on
                macOS too, where RLIMIT_AS is not enforced; there it reads "phys_footprint", which
                also counts swapped and compressed memory),
  - crash    -> only the child dies; the API sees "no answer" and reports it.

A fresh process per file (the "spawn" method: a clean interpreter, no copied state), at most
`max_workers` at the same time: a small pool of parser processes. Starting one costs ~0.5 s,
which is nothing next to parsing and embedding, and killing a stuck one is clean.
"""

import asyncio
import ctypes
import logging
import multiprocessing
import os
import resource
import sys
import threading
import time
from collections.abc import Callable
from multiprocessing.connection import Connection
from typing import Any

from core.ingestion.errors import IngestionError, ParseError, ParseResourceError, ParseTimeoutError

logger = logging.getLogger(__name__)

_CTX = multiprocessing.get_context("spawn")
MEMORY_EXIT_CODE = 86  # the watchdog's exit code
TIMEOUT_MESSAGE = "Reading this file took too long and was stopped. It may be damaged or too complex."
MEMORY_MESSAGE = "Reading this file needed too much memory and was stopped. It may be damaged or too complex."
CRASH_MESSAGE = "The file reader stopped unexpectedly. The file may be damaged."

_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()


def _worker_slots(max_workers: int) -> threading.BoundedSemaphore:
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(max(1, max_workers))
        return _slots


class _RusageInfoV0(ctypes.Structure):
    """The start of macOS's `struct rusage_info_v0` (<libproc.h>), up to the field we need."""

    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups",
            "ri_pageins", "ri_wired_size", "ri_resident_size", "ri_phys_footprint",
            "ri_proc_start_abstime", "ri_proc_exit_abstime",
        )
    ]  # fmt: skip


def _macos_footprint_bytes() -> int | None:
    """macOS "phys_footprint" (Activity Monitor's "Memory"): counts compressed and swapped-out
    pages too. Resident memory alone is not enough on a Mac under memory pressure: the OS
    swaps the child's pages out as fast as it writes them, so RSS stays low while the process
    really holds far more than its budget."""
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        info = _RusageInfoV0()
        if libproc.proc_pid_rusage(os.getpid(), 0, ctypes.byref(info)) != 0:  # 0 = RUSAGE_INFO_V0
            return None
        return int(info.ri_phys_footprint)
    except (OSError, AttributeError):
        return None


def _linux_statm_bytes(field: int) -> int | None:
    """/proc/self/statm: field 0 = virtual size (address space), field 1 = resident memory (now)."""
    try:
        with open("/proc/self/statm") as statm:
            pages = int(statm.read().split()[field])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _linux_rss_bytes() -> int | None:
    """CURRENT resident memory. Not ru_maxrss: that is the PEAK, and Linux carries the parent's
    peak into a spawned child (fork + exec), so a child of a big API process would look
    "over budget" the moment it starts."""
    return _linux_statm_bytes(1)


def _memory_used_bytes() -> int:
    if sys.platform == "darwin":
        footprint = _macos_footprint_bytes()
        if footprint is not None:
            return footprint
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # macOS: bytes
    rss = _linux_rss_bytes()
    # No /proc (unusual): skip the watchdog's check; RLIMIT_AS still enforces the limit on Linux.
    return rss if rss is not None else 0


def _limit_memory(memory_bytes: int) -> None:
    """Inside the child: a watchdog everywhere (the budget on REAL memory) + a hard limit where
    supported (a backstop for allocations faster than the watchdog's 50 ms check)."""

    def watchdog() -> None:
        while True:
            if _memory_used_bytes() > memory_bytes:
                os._exit(MEMORY_EXIT_CODE)
            time.sleep(0.05)

    # Start the thread BEFORE the hard limit: its stack needs address space too.
    threading.Thread(target=watchdog, daemon=True).start()
    if sys.platform.startswith("linux"):
        # RLIMIT_AS counts address space, not memory: after importing PyMuPDF / lxml a child has
        # already RESERVED more than a typical budget without using it. A limit of just the
        # budget would fail every allocation, so the backstop is "reserved now + budget".
        reserved = _linux_statm_bytes(0) or 0
        try:
            resource.setrlimit(resource.RLIMIT_AS, (reserved + memory_bytes, reserved + memory_bytes))
        except (ValueError, OSError):
            pass


def _child_main(conn: Connection, target: Callable[..., Any], args: tuple[Any, ...], memory_bytes: int) -> None:
    from core.observability.request_context import setup_logging

    setup_logging()
    _limit_memory(memory_bytes)
    try:
        conn.send(("ok", target(*args)))
    except IngestionError as exc:
        conn.send(("ingestion_error", type(exc).__name__, exc.user_message))
    except MemoryError:
        conn.send(("memory", None))
    except BaseException:  # noqa: BLE001
        logging.getLogger(__name__).exception("isolated_parse_failed")
        conn.send(("error", None))
    finally:
        conn.close()


def _error_class(name: str) -> type[IngestionError]:
    from core.ingestion import errors

    cls = getattr(errors, name, None)
    return cls if isinstance(cls, type) and issubclass(cls, IngestionError) else ParseError


def run_isolated_blocking(
    target: Callable[..., Any], args: tuple[Any, ...], *, timeout_s: float, memory_mb: int, max_workers: int = 2
) -> Any:
    """Call target(*args) in a child process; return its (picklable) result or raise IngestionError.
    `target` must be a module-level function (the child imports it by name)."""
    slots = _worker_slots(max_workers)
    with slots:
        receive, send = _CTX.Pipe(duplex=False)
        process = _CTX.Process(target=_child_main, args=(send, target, args, memory_mb * 1024 * 1024), daemon=True)
        started = time.monotonic()
        process.start()
        send.close()  # only the child writes; we see EOF if it dies
        try:
            if not receive.poll(timeout_s):
                process.kill()
                process.join(5)
                logger.warning("isolated_parse_timeout after=%.1fs", time.monotonic() - started)
                raise ParseTimeoutError(TIMEOUT_MESSAGE)
            try:
                message = receive.recv()
            except EOFError:
                message = None
        finally:
            receive.close()
        process.join(5)
        if process.is_alive():
            process.kill()
            process.join(5)

    if message is None:  # the child died without answering: watchdog, OOM killer or a crash
        code = process.exitcode
        logger.warning("isolated_parse_died exitcode=%s", code)
        raise ParseResourceError(MEMORY_MESSAGE if code in (MEMORY_EXIT_CODE, -9) else CRASH_MESSAGE)
    kind = message[0]
    if kind == "ok":
        return message[1]
    if kind == "ingestion_error":
        raise _error_class(message[1])(message[2])
    if kind == "memory":
        raise ParseResourceError(MEMORY_MESSAGE)
    raise ParseError("We couldn't read this file. It may be damaged or use an unsupported feature.")


async def run_isolated(
    target: Callable[..., Any], *args: Any, timeout_s: float, memory_mb: int, max_workers: int = 2
) -> Any:
    """Async wrapper: waiting for the child happens in a thread, so the event loop stays free."""
    return await asyncio.to_thread(
        run_isolated_blocking, target, args, timeout_s=timeout_s, memory_mb=memory_mb, max_workers=max_workers
    )
