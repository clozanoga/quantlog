"""
The event registry: the core taxonomy plus each project's own events.

A project adds names inside the core domains with ``register_events()``; it
cannot redefine a core name or another project's. Old names keep working as
aliases of their v1 names.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any

from ..errors import EventValidationError
from .core import CORE_EVENTS, DOMAINS, SETUP_DOMAINS, SYMBOL_DOMAINS, EventSpec

NAME_RE = re.compile(r"^[a-z]+\.[a-z][a-z0-9_]*$")

#: Pre-v1 names (trend-following-strategies, FollowerTradingSystem) and their v1 names.
ALIASES: dict[str, str] = {
    "trade.order_cancelled": "order.cancelled",
    "trade.trend_break_close": "trade.closed",
    "system.backtest_started": "system.run_started",
    "system.backtest_completed": "system.run_stopped",
    "system.backtest_summary": "system.run_stopped",
    "system.chart_written": "system.outputs_written",
    "system.chart_failed": "system.report_failed",
    "system.export_failed": "system.report_failed",
    "system.weekly_report": "system.report_written",
    "system.ws_connection_error": "system.ws_error",
    "market.htf_data_loaded": "market.data_loaded",
}

#: The name plain ``logger.info(...)`` records carry.
PLAIN_EVENT = "log"

_lock = threading.Lock()
_registered: dict[str, EventSpec] = {}


def register_events(owner: str,
                    events: Mapping[str, Iterable[str] | EventSpec] | Iterable[str],
                    *, level: int = logging.INFO) -> None:
    """
    Add a project's own event names to the taxonomy.

    Calling it again with the same definitions is harmless, so entry points and
    tests can both call it.

    Args:
        owner: The project registering them, e.g. ``"hedged-grid"``.
        events: Event names, or a mapping of each name to its required payload
            keys (or to a full ``EventSpec``).
        level: The default level of names given without an ``EventSpec``.

    Raises:
        EventValidationError: A name is malformed, outside the core domains,
            a core name or alias, or already registered by another project.
    """
    items: list[tuple[str, Iterable[str] | EventSpec]]
    if isinstance(events, Mapping):
        items = list(events.items())
    else:
        items = [(name, ()) for name in events]

    specs = []
    for name, definition in items:
        if not NAME_RE.match(name):
            raise EventValidationError(f"{name!r}: event names read 'domain.verb_noun'")
        domain = name.split(".", 1)[0]
        if domain not in DOMAINS:
            raise EventValidationError(
                f"{name!r}: domain {domain!r} is not one of {', '.join(DOMAINS)}")
        if name in CORE_EVENTS or name in ALIASES:
            raise EventValidationError(f"{name!r} is a core event name; use it as it is")
        if isinstance(definition, EventSpec):
            spec = EventSpec(name, definition.level, frozenset(definition.required), owner)
        else:
            spec = EventSpec(name, level, frozenset(definition), owner)
        specs.append(spec)

    with _lock:
        for spec in specs:
            existing = _registered.get(spec.name)
            if existing is not None and existing != spec:
                raise EventValidationError(
                    f"{spec.name!r} is already registered by {existing.owner!r} "
                    f"with other settings")
        for spec in specs:
            _registered[spec.name] = spec


def unregister_all() -> None:
    """Forget every project event (tests)."""
    with _lock:
        _registered.clear()


def resolve(name: str) -> tuple[str, EventSpec | None]:
    """
    Resolve an event name to its v1 name and specification.

    Returns:
        The v1 name (aliases followed) and its spec, or None when unknown.
    """
    canonical = ALIASES.get(name, name)
    spec = CORE_EVENTS.get(canonical) or _registered.get(canonical)
    return canonical, spec


def known_names() -> frozenset[str]:
    """Every name currently accepted: core, registered and aliases."""
    return frozenset(CORE_EVENTS) | frozenset(_registered) | frozenset(ALIASES)


def problems(name: str, spec: EventSpec | None, payload: Mapping[str, Any],
             symbol: str | None, setup_id: str | None,
             reserved: frozenset[str]) -> list[str]:
    """
    List what an event breaks in the taxonomy; empty when it is valid.

    Args:
        name: The v1 event name.
        spec: Its specification, None when unknown.
        payload: The event's payload.
        symbol: The resolved symbol (explicit or bound).
        setup_id: The resolved setup id (explicit or bound).
        reserved: Keys a payload may not use.
    """
    found: list[str] = []
    if spec is None:
        found.append(f"unknown event {name!r}")
        domain = name.split(".", 1)[0]
    else:
        domain = spec.domain
        missing = sorted(spec.required - payload.keys())
        if missing:
            found.append(f"{name}: missing payload keys {', '.join(missing)}")
    clashes = sorted(reserved & payload.keys())
    if clashes:
        found.append(f"{name}: payload keys {', '.join(clashes)} shadow envelope fields")
    if domain in SYMBOL_DOMAINS and not symbol:
        found.append(f"{name}: no symbol (pass symbol= or bind(symbol=...))")
    if domain in SETUP_DOMAINS and not setup_id:
        found.append(f"{name}: no setup_id (pass setup_id= or bind(setup_id=...))")
    return found
