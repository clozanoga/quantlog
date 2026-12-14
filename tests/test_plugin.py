from __future__ import annotations

from decimal import Decimal

import pytest

from quantlog import E, bind, event, get_logger

log = get_logger("tests.plugin")


def test_qlog_captures_records_in_memory_synchronously(qlog) -> None:
    with bind(symbol="SOL-USDT", setup_id="S1"):
        event(log, E.TRADE_STOP_MOVED, "stop", side="LONG", old_stop=Decimal("52.0917"),
              new_stop=Decimal("52.1123"))
    record = qlog.assert_event("trade.stop_moved", symbol="SOL-USDT",
                               new_stop=Decimal("52.1123"))
    assert record["mode"] == "test" and record["run_id"] == qlog.run_id


def test_assert_event_explains_what_it_saw(qlog) -> None:
    event(log, E.MARKET_DATA_LOADED, "x", rows=3)
    with pytest.raises(AssertionError, match=r"market.data_loaded records had \{'rows': 3\}"):
        qlog.assert_event("market.data_loaded", rows=4)
    with pytest.raises(AssertionError, match="events seen: log, market.data_loaded, "
                                             "system.run_started"):
        log.info("plain")
        qlog.assert_event("trade.closed")


def test_clear_forgets_earlier_records(qlog) -> None:
    event(log, E.MARKET_DATA_LOADED, "x")
    qlog.clear()
    assert qlog.records == [] and qlog.events() == []
