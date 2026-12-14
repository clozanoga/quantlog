"""Exceptions raised by quantlog."""

from __future__ import annotations


class QuantlogError(Exception):
    """Base class of every quantlog error."""


class ConfigurationError(QuantlogError):
    """``configure()`` or a ``LoggingConfig`` was given settings it cannot use."""


class EventValidationError(QuantlogError):
    """An event broke the taxonomy (raised in ``test`` and ``dev`` only)."""


class LedgerError(QuantlogError):
    """The ledger cannot be opened or written."""


class LedgerModeError(LedgerError):
    """A backtest or test run tried to write the shared live/paper ledger."""


class LedgerLockedError(LedgerError):
    """Another process already writes this ledger file."""
