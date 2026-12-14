"""
Correlation context: who wrote a record, and which flow it belongs to.

Process identity (service, strategy, env, mode, version, run id, host, pid) is
set once by ``configure()`` and shared by every thread. The flow fields
(symbol, setup id, order id, market time) are ``contextvars``: each thread or
asyncio task binds its own, and ``bind()`` restores the previous values when
its block ends.
"""

from __future__ import annotations

import contextvars
import os
import socket
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class ProcessIdentity:
    """The envelope fields that are the same on every record of a process."""

    service: str = "-"
    strategy: str = "-"
    env: str = "dev"
    mode: str = "test"
    version: str = "unknown"
    run_id: str = "-"
    host: str = field(default_factory=socket.gethostname)
    pid: int = field(default_factory=os.getpid)


_identity = ProcessIdentity()
_clock: Callable[[], Any] | None = None

_symbol: contextvars.ContextVar[str | None] = contextvars.ContextVar("quantlog_symbol",
                                                                    default=None)
_setup_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("quantlog_setup_id",
                                                                      default=None)
_order_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("quantlog_order_id",
                                                                      default=None)
_event_ts: contextvars.ContextVar[Any] = contextvars.ContextVar("quantlog_event_ts",
                                                               default=None)

_BOUND = {"symbol": _symbol, "setup_id": _setup_id, "order_id": _order_id,
          "event_ts": _event_ts}


def mint_run_id() -> str:
    """A fresh run id: the UTC start stamp and four random hex digits."""
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"


def identity() -> ProcessIdentity:
    """The process identity in force."""
    return _identity


def set_identity(value: ProcessIdentity) -> None:
    """Replace the process identity (``configure()`` does this once)."""
    global _identity
    _identity = value


def set_clock(clock: Callable[[], Any] | None) -> None:
    """
    Set the market-time clock that fills ``event_ts`` when nothing is bound.

    Backtests pass their simulated clock, so every record carries the candle
    time it was written at. The callable may return a datetime, epoch seconds,
    epoch milliseconds or an ISO string. None removes the clock.
    """
    global _clock
    _clock = clock


def clock() -> Callable[[], Any] | None:
    """The market-time clock in force, if any."""
    return _clock


def current() -> dict[str, Any]:
    """The bound flow fields of the calling thread or task (unset ones left out)."""
    return {name: var.get() for name, var in _BOUND.items() if var.get() is not None}


@contextmanager
def bind(*, symbol: str | None = None, setup_id: str | None = None,
         order_id: str | None = None, event_ts: Any = None) -> Iterator[None]:
    """
    Bind flow fields to every record written inside the block.

    Args:
        symbol: The instrument the flow trades.
        setup_id: The setup the flow works, from arming to close.
        order_id: The exchange order the flow handles.
        event_ts: The market time of what the flow handles (candle close,
            fill time).
    """
    values = {"symbol": symbol, "setup_id": setup_id, "order_id": order_id,
              "event_ts": event_ts}
    tokens = [(_BOUND[name], _BOUND[name].set(value))
              for name, value in values.items() if value is not None]
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def reset() -> None:
    """Forget the identity and clock (tests; ``shutdown()``)."""
    set_identity(ProcessIdentity())
    set_clock(None)
