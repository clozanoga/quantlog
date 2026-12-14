"""
quantlog: one logging and ledger format for every trading project.

Entry points configure it once::

    import quantlog
    quantlog.configure(service="trend-following", strategy="donchian",
                       mode="live", env="prod",
                       config=quantlog.LoggingConfig.from_toml("config/logging.toml"))

Every other module only gets a logger and writes events::

    from quantlog import E, bind, event, get_logger

    log = get_logger(__name__)
    with bind(symbol="SOL-USDT", setup_id=setup.id):
        event(log, E.TRADE_OPENED, "LONG opened at %s", entry,
              side="LONG", qty=qty, entry_price=entry, ledger=True)

Importing quantlog or calling ``get_logger`` has no side effects: nothing is
written anywhere until ``configure()`` runs.
"""

from __future__ import annotations

import logging

from .config import LoggingConfig
from .context import bind, set_clock
from .errors import (
    ConfigurationError,
    EventValidationError,
    LedgerError,
    LedgerLockedError,
    LedgerModeError,
    QuantlogError,
)
from .events import CORE_EVENTS, E, EventSpec, register_events
from .hooks import install_asyncio
from .runtime import (
    __version__,
    configure,
    event,
    flush,
    is_configured,
    ledger_rows,
    log_file,
    shutdown,
    start_heartbeat,
    stats,
)

__all__ = [
    "CORE_EVENTS", "ConfigurationError", "E", "EventSpec", "EventValidationError",
    "LedgerError", "LedgerLockedError", "LedgerModeError", "LoggingConfig", "QuantlogError",
    "__version__", "bind", "configure", "event", "flush", "get_logger", "install_asyncio",
    "is_configured", "ledger_rows", "log_file", "register_events", "set_clock", "shutdown",
    "start_heartbeat", "stats",
]


def get_logger(name: str) -> logging.Logger:
    """
    The logger of a module: pass ``__name__``.

    No side effects: the record's domain comes from its event name, not from
    the logger, and records go nowhere until ``configure()``.
    """
    if not name:
        raise ValueError("pass the module's __name__")
    return logging.getLogger(name)
