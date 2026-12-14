"""
Process hooks: uncaught exceptions, warnings and SIGTERM become records.

``configure()`` installs them and ``shutdown()`` puts the previous ones back.
An uncaught exception in any thread becomes a CRITICAL
``system.unhandled_exception`` with its traceback in ``error``; SIGTERM writes
``system.run_stopping``, drains the queue and exits with status 143, so
``systemctl restart`` loses nothing.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import threading
from collections.abc import Callable
from types import TracebackType
from typing import Any

_log = logging.getLogger("quantlog")

_saved: dict[str, Any] = {}


def _report(where: str, exc_info: tuple[type[BaseException], BaseException,
                                        TracebackType | None]) -> None:
    from .runtime import event  # late: runtime imports this module

    event(_log, "system.unhandled_exception", "Unhandled exception in %s", where,
          exc_info=exc_info, where=where)


def _sys_hook(exc_type: type[BaseException], exc: BaseException,
              tb: TracebackType | None) -> None:
    previous: Callable[..., Any] = _saved.get("sys", sys.__excepthook__)
    if issubclass(exc_type, KeyboardInterrupt):
        previous(exc_type, exc, tb)
        return
    try:
        _report("main thread", (exc_type, exc, tb))
        from .runtime import flush
        flush(2.0)
    except Exception:
        previous(exc_type, exc, tb)


def _thread_hook(args: threading.ExceptHookArgs) -> None:
    previous: Callable[..., Any] = _saved.get("threading", threading.__excepthook__)
    if args.exc_type is SystemExit or args.exc_value is None:
        previous(args)
        return
    name = args.thread.name if args.thread is not None else "unknown thread"
    try:
        _report(f"thread {name}", (args.exc_type, args.exc_value, args.exc_traceback))
    except Exception:
        previous(args)


def asyncio_handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """
    An asyncio exception handler that writes ``system.unhandled_exception``.

    Install it with ``install_asyncio()`` from inside the running loop, or pass
    it to ``loop.set_exception_handler`` yourself.
    """
    exc = context.get("exception")
    where = f"asyncio: {context.get('message', 'task failed')}"
    if isinstance(exc, BaseException):
        _report(where, (type(exc), exc, exc.__traceback__))
    else:
        from .runtime import event

        event(_log, "system.unhandled_exception", "%s", where, where=where)


def install_asyncio(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Route a loop's unhandled task exceptions to quantlog (default: the running loop)."""
    (loop or asyncio.get_running_loop()).set_exception_handler(asyncio_handler)


def install(*, handle_sigterm: bool) -> None:
    """Install the exception, warning and (optionally) SIGTERM hooks."""
    if "sys" not in _saved:
        _saved["sys"] = sys.excepthook
        _saved["threading"] = threading.excepthook
        sys.excepthook = _sys_hook
        threading.excepthook = _thread_hook
        logging.captureWarnings(True)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        install_asyncio(loop)
    if handle_sigterm and threading.current_thread() is threading.main_thread() \
            and signal.getsignal(signal.SIGTERM) in (signal.SIG_DFL, None) \
            and "sigterm" not in _saved:
        _saved["sigterm"] = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _on_sigterm)


def _on_sigterm(signum: int, frame: Any) -> None:
    from .runtime import event, flush

    event(_log, "system.run_stopping", "Stopping on SIGTERM", reason="SIGTERM")
    flush(5.0)
    raise SystemExit(128 + signum)


def uninstall() -> None:
    """Put back the hooks that were in place before ``install()``."""
    if "sys" in _saved:
        if sys.excepthook is _sys_hook:
            sys.excepthook = _saved["sys"]
        if threading.excepthook is _thread_hook:
            threading.excepthook = _saved["threading"]
        logging.captureWarnings(False)
        del _saved["sys"], _saved["threading"]
    if "sigterm" in _saved:
        if threading.current_thread() is threading.main_thread() \
                and signal.getsignal(signal.SIGTERM) is _on_sigterm:
            signal.signal(signal.SIGTERM, _saved["sigterm"])
        del _saved["sigterm"]
