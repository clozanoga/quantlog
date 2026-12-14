"""
The pytest plugin: every project that installs quantlog gets the ``qlog`` fixture.

``qlog`` configures a ``test`` run that writes nothing to disk: records go to
memory, synchronously, so a test can assert on them right after the call.
Unknown events and missing payload keys raise, so taxonomy mistakes fail CI.

::

    def test_stop_moves_only_on_change(qlog, strategy):
        for _ in range(10):
            strategy.on_tick(price=52.1123)
        assert len(qlog.events("trade.stop_moved")) == 1
        qlog.assert_event("trade.stop_moved", symbol="SOL-USDT", new_stop=Decimal("52.1123"))
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from .config import LoggingConfig
from .envelope import RECORD_FIELDS
from .events.registry import resolve
from .runtime import configure, ledger_rows, shutdown
from .sinks import MemorySink


class Capture:
    """What a test run wrote: log records and ledger rows."""

    def __init__(self, sink: MemorySink, run_id: str):
        self._sink = sink
        self.run_id = run_id

    @property
    def records(self) -> list[dict[str, Any]]:
        """Every record, in order."""
        return list(self._sink.records)

    @property
    def ledger(self) -> list[dict[str, Any]]:
        """Every ledger row, in order."""
        return ledger_rows()

    def events(self, name: str | None = None) -> list[dict[str, Any]]:
        """Records of one event (aliases resolved), or every record with an event name."""
        if name is None:
            return [record for record in self._sink.records if record["event"] != "log"]
        wanted, _ = resolve(name)
        return [record for record in self._sink.records if record["event"] == wanted]

    def assert_event(self, name: str, **fields: Any) -> dict[str, Any]:
        """
        Assert that a record of ``name`` has every given field, and return it.

        Envelope fields (``symbol``, ``level``, ...) are compared on the record,
        anything else on its payload.
        """
        candidates = self.events(name)
        for record in candidates:
            if all(_value(record, key) == value for key, value in fields.items()):
                return record
        seen = ", ".join(sorted({record["event"] for record in self._sink.records})) or "none"
        detail = "; ".join(
            str({key: _value(record, key) for key in fields}) for record in candidates[:5])
        raise AssertionError(
            f"no {name} record with {fields}"
            + (f"; {name} records had {detail}" if candidates else f"; events seen: {seen}"))

    def clear(self) -> None:
        """Forget the records so far."""
        self._sink.records.clear()
        self._sink.lines.clear()


_MISSING = object()


def _value(record: dict[str, Any], key: str) -> Any:
    if key in RECORD_FIELDS:
        return record.get(key, _MISSING)
    return record.get("payload", {}).get(key, _MISSING)


@pytest.fixture
def qlog() -> Iterator[Capture]:
    """A configured ``test`` run that keeps records and ledger rows in memory."""
    sink = MemorySink()
    run_id = configure(service="test", strategy="test", mode="test", env="dev",
                       config=LoggingConfig(console="off"), install_hooks=False,
                       handle_sigterm=False, extra_sinks=[sink])
    try:
        yield Capture(sink, run_id)
    finally:
        shutdown(emit=False)
