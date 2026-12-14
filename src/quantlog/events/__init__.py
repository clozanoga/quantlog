"""The event taxonomy: core names, project extensions and aliases."""

from .core import CORE_EVENTS, DOMAINS, LEDGER_DOMAINS, E, EventSpec
from .registry import ALIASES, PLAIN_EVENT, known_names, register_events, resolve

__all__ = [
    "ALIASES", "CORE_EVENTS", "DOMAINS", "LEDGER_DOMAINS", "PLAIN_EVENT", "E", "EventSpec",
    "known_names", "register_events", "resolve",
]
