"""
The core event taxonomy shared by every project.

Event names are the machine API of a record: dashboards, alerts, tests and the
ledger key on them, so a shipped name is never renamed (a rename is an alias,
see ``registry.ALIASES``). Names read ``domain.verb_noun``, past tense for
things that happened.

Each event has a default level and the payload keys it must carry.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

DOMAINS = ("system", "market", "signal", "order", "trade", "risk")

#: Domains whose events must name the instrument.
SYMBOL_DOMAINS = frozenset({"signal", "order", "trade", "risk"})

#: Domains whose events must name the setup.
SETUP_DOMAINS = frozenset({"trade"})

#: Domains the ledger accepts.
LEDGER_DOMAINS = frozenset({"signal", "order", "trade", "risk"})


@dataclass(frozen=True)
class EventSpec:
    """One event: its name, default level and required payload keys."""

    name: str
    level: int = logging.INFO
    required: frozenset[str] = frozenset()
    owner: str = "core"

    @property
    def domain(self) -> str:
        return self.name.split(".", 1)[0]


DEBUG, INFO, WARNING, ERROR, CRITICAL = (logging.DEBUG, logging.INFO, logging.WARNING,
                                         logging.ERROR, logging.CRITICAL)


def _spec(name: str, level: int = INFO, *required: str) -> EventSpec:
    return EventSpec(name, level, frozenset(required))


_ORDER = ("side", "role", "qty", "price")

CORE_EVENTS: dict[str, EventSpec] = {spec.name: spec for spec in (
    # system: lifecycle, connectivity, supervision
    _spec("system.run_started", INFO, "config_sha256", "git_sha"),
    _spec("system.run_stopping", INFO),
    _spec("system.run_stopped", INFO),
    _spec("system.config_loaded", INFO),
    _spec("system.heartbeat", INFO),
    _spec("system.ws_connected", INFO),
    _spec("system.ws_subscribed", INFO),
    _spec("system.ws_disconnected", WARNING),
    _spec("system.ws_error", ERROR),
    _spec("system.api_error", ERROR, "operation", "code"),
    _spec("system.strategy_error", ERROR),
    _spec("system.notify_failed", WARNING),
    _spec("system.outputs_written", INFO),
    _spec("system.report_written", INFO),
    _spec("system.report_failed", ERROR),
    _spec("system.clock_unsynced", WARNING),
    _spec("system.unhandled_exception", CRITICAL),
    _spec("system.records_dropped", WARNING, "count"),
    _spec("system.ledger_write_failed", CRITICAL),
    _spec("system.ledger_repaired", WARNING, "path"),
    # market: data and requests
    _spec("market.data_loaded", INFO),
    _spec("market.data_dropped", WARNING),
    _spec("market.data_duplicates", WARNING),
    _spec("market.data_stale", WARNING),
    _spec("market.data_refresh_failed", ERROR),
    _spec("market.candle", DEBUG),
    _spec("market.request", DEBUG, "method", "path"),
    _spec("market.funding_rate", INFO),
    # signal: entry triggers
    _spec("signal.armed", INFO, "side", "trigger"),
    _spec("signal.disarmed", INFO, "side"),
    _spec("signal.evaluated", DEBUG),
    _spec("signal.triggered", INFO, "side", "trigger"),
    # order: one small set of names for every strategy's orders, told apart by role
    _spec("order.placed", INFO, *_ORDER),
    _spec("order.amended", INFO, *_ORDER),
    _spec("order.cancelled", INFO, "side", "role"),
    _spec("order.rejected", WARNING, "side", "role", "reason"),
    _spec("order.filled", INFO, *_ORDER),
    _spec("order.partially_filled", INFO, *_ORDER),
    # trade: the setup lifecycle
    _spec("trade.opened", INFO, "side", "qty", "entry_price"),
    _spec("trade.entry_rested", INFO, "side", "qty", "price"),
    _spec("trade.tp_filled", INFO, "side", "qty", "price"),
    _spec("trade.stop_moved", INFO, "side", "old_stop", "new_stop"),
    _spec("trade.closed", INFO, "side", "qty", "entry_price", "exit_price", "fees_usdt",
          "realized_pnl_usdt", "reason"),
    # risk: caps, rejections, skips, circuit breakers
    _spec("risk.cap_blocked", WARNING, "reason"),
    _spec("risk.zero_size_skipped", WARNING, "reason"),
    _spec("risk.margin_insufficient", WARNING, "reason"),
    _spec("risk.margin_recovered", INFO, "reason"),
    _spec("risk.cooldown_active", INFO, "reason"),
    _spec("risk.kill_switch", ERROR, "reason"),
    _spec("risk.halted", ERROR, "reason"),
)}

#: Order roles in use. Not enforced: a project may add its own.
ORDER_ROLES = ("entry", "grid", "trend", "tp", "sl", "rebalance", "tp_remainder")

#: Reasons ``trade.closed`` uses across projects. Not enforced.
CLOSE_REASONS = ("tp_exhausted", "trend_break", "stop", "manual", "kill_switch")


class E:
    """
    Core event names as constants: ``E.TRADE_OPENED == "trade.opened"``.

    Each constant is the name upper-cased with the dot as an underscore; a test
    checks this class against ``CORE_EVENTS`` so the two cannot drift.
    """

    SYSTEM_RUN_STARTED = "system.run_started"
    SYSTEM_RUN_STOPPING = "system.run_stopping"
    SYSTEM_RUN_STOPPED = "system.run_stopped"
    SYSTEM_CONFIG_LOADED = "system.config_loaded"
    SYSTEM_HEARTBEAT = "system.heartbeat"
    SYSTEM_WS_CONNECTED = "system.ws_connected"
    SYSTEM_WS_SUBSCRIBED = "system.ws_subscribed"
    SYSTEM_WS_DISCONNECTED = "system.ws_disconnected"
    SYSTEM_WS_ERROR = "system.ws_error"
    SYSTEM_API_ERROR = "system.api_error"
    SYSTEM_STRATEGY_ERROR = "system.strategy_error"
    SYSTEM_NOTIFY_FAILED = "system.notify_failed"
    SYSTEM_OUTPUTS_WRITTEN = "system.outputs_written"
    SYSTEM_REPORT_WRITTEN = "system.report_written"
    SYSTEM_REPORT_FAILED = "system.report_failed"
    SYSTEM_CLOCK_UNSYNCED = "system.clock_unsynced"
    SYSTEM_UNHANDLED_EXCEPTION = "system.unhandled_exception"
    SYSTEM_RECORDS_DROPPED = "system.records_dropped"
    SYSTEM_LEDGER_WRITE_FAILED = "system.ledger_write_failed"
    SYSTEM_LEDGER_REPAIRED = "system.ledger_repaired"

    MARKET_DATA_LOADED = "market.data_loaded"
    MARKET_DATA_DROPPED = "market.data_dropped"
    MARKET_DATA_DUPLICATES = "market.data_duplicates"
    MARKET_DATA_STALE = "market.data_stale"
    MARKET_DATA_REFRESH_FAILED = "market.data_refresh_failed"
    MARKET_CANDLE = "market.candle"
    MARKET_REQUEST = "market.request"
    MARKET_FUNDING_RATE = "market.funding_rate"

    SIGNAL_ARMED = "signal.armed"
    SIGNAL_DISARMED = "signal.disarmed"
    SIGNAL_EVALUATED = "signal.evaluated"
    SIGNAL_TRIGGERED = "signal.triggered"

    ORDER_PLACED = "order.placed"
    ORDER_AMENDED = "order.amended"
    ORDER_CANCELLED = "order.cancelled"
    ORDER_REJECTED = "order.rejected"
    ORDER_FILLED = "order.filled"
    ORDER_PARTIALLY_FILLED = "order.partially_filled"

    TRADE_OPENED = "trade.opened"
    TRADE_ENTRY_RESTED = "trade.entry_rested"
    TRADE_TP_FILLED = "trade.tp_filled"
    TRADE_STOP_MOVED = "trade.stop_moved"
    TRADE_CLOSED = "trade.closed"

    RISK_CAP_BLOCKED = "risk.cap_blocked"
    RISK_ZERO_SIZE_SKIPPED = "risk.zero_size_skipped"
    RISK_MARGIN_INSUFFICIENT = "risk.margin_insufficient"
    RISK_MARGIN_RECOVERED = "risk.margin_recovered"
    RISK_COOLDOWN_ACTIVE = "risk.cooldown_active"
    RISK_KILL_SWITCH = "risk.kill_switch"
    RISK_HALTED = "risk.halted"
