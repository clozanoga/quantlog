from __future__ import annotations

import logging
from pathlib import Path

import pytest

import quantlog
from quantlog import E, EventValidationError, event, get_logger, register_events
from quantlog.events import CORE_EVENTS, resolve
from quantlog.events.core import EventSpec

log = get_logger("tests.events")


def test_e_constants_match_the_core_taxonomy_exactly() -> None:
    constants = {name: value for name, value in vars(E).items() if name.isupper()}
    assert set(constants.values()) == set(CORE_EVENTS)
    for name, value in constants.items():
        assert name == value.replace(".", "_").upper()


def test_every_core_name_reads_domain_verb_noun() -> None:
    from quantlog.events.registry import NAME_RE

    assert all(NAME_RE.match(name) for name in CORE_EVENTS)


def test_register_events_adds_names_and_is_idempotent() -> None:
    register_events("hedged-grid", {"trade.level_added": {"side", "level_index"}})
    register_events("hedged-grid", {"trade.level_added": {"side", "level_index"}})
    name, spec = resolve("trade.level_added")
    assert spec is not None and spec.owner == "hedged-grid"
    assert spec.required == {"side", "level_index"}


def test_register_events_accepts_a_spec_with_its_own_level() -> None:
    register_events("hedged-grid", {"signal.trend_paused": EventSpec(
        "signal.trend_paused", logging.WARNING, frozenset({"side"}))})
    assert resolve("signal.trend_paused")[1].level == logging.WARNING  # type: ignore[union-attr]


@pytest.mark.parametrize("name, message", [
    ("TradeOpened", "domain.verb_noun"),
    ("billing.invoice_sent", "is not one of"),
    ("trade.opened", "core event name"),
    ("trade.order_cancelled", "core event name"),  # an alias
])
def test_register_events_refuses_bad_names(name: str, message: str) -> None:
    with pytest.raises(EventValidationError, match=message):
        register_events("p", [name])


def test_register_events_refuses_another_projects_name() -> None:
    register_events("a", {"signal.custom": {"side"}})
    with pytest.raises(EventValidationError, match="already registered by 'a'"):
        register_events("b", {"signal.custom": {"side"}})


def test_aliases_resolve_to_v1_names() -> None:
    assert resolve("trade.order_cancelled")[0] == "order.cancelled"
    assert resolve("system.backtest_started")[0] == "system.run_started"


def test_alias_is_written_under_its_v1_name(qlog) -> None:
    event(log, "trade.order_cancelled", "cancel", symbol="SOL-USDT", side="LONG", role="tp")
    assert qlog.events("order.cancelled")[0]["event"] == "order.cancelled"


@pytest.mark.parametrize("call, message", [
    (lambda: event(log, "signal.made_up"), "unknown event 'signal.made_up'"),
    (lambda: event(log, E.TRADE_CLOSED, symbol="S", setup_id="X", side="LONG"),
     "missing payload keys entry_price, exit_price, fees_usdt, qty, realized_pnl_usdt, reason"),
    (lambda: event(log, E.SIGNAL_ARMED, side="LONG", trigger=1), "no symbol"),
    (lambda: event(log, E.TRADE_STOP_MOVED, symbol="S", side="LONG", old_stop=1, new_stop=2),
     "no setup_id"),
    (lambda: event(log, E.MARKET_DATA_LOADED, seq=3), "payload keys seq shadow envelope"),
])
def test_validation_raises_in_test_mode(qlog, call, message: str) -> None:
    with pytest.raises(EventValidationError, match=message):
        call()


def test_bound_symbol_and_setup_satisfy_validation(qlog) -> None:
    with quantlog.bind(symbol="SOL-USDT", setup_id="S1"):
        event(log, E.TRADE_STOP_MOVED, "stop", side="LONG", old_stop=1, new_stop=2)
    qlog.assert_event(E.TRADE_STOP_MOVED, symbol="SOL-USDT", setup_id="S1", new_stop=2)


def test_prod_writes_and_tags_invalid_events_instead_of_raising(configure_run,
                                                                tmp_path: Path) -> None:
    run = configure_run(mode="live", env="prod",
                        config=quantlog.LoggingConfig(console="off", dir=str(tmp_path)))
    event(log, "signal.made_up", "who knows", value=1)
    event(log, E.SIGNAL_ARMED, "armed", side="LONG")  # no trigger, no symbol
    unknown, = run.events("signal.made_up")
    assert unknown["event_unknown"] is True
    assert unknown["payload_invalid"] == ["unknown event 'signal.made_up'",
                                          "signal.made_up: no symbol (pass symbol= or "
                                          "bind(symbol=...))"]
    armed, = run.events("signal.armed")
    assert "event_unknown" not in armed
    assert any("missing payload keys trigger" in issue for issue in armed["payload_invalid"])
    assert quantlog.stats()["invalid"] == 2


def test_events_take_their_default_level(qlog) -> None:
    event(log, E.SYSTEM_API_ERROR, "boom", operation="x", code=1)
    event(log, E.MARKET_CANDLE, "candle")
    assert qlog.events("system.api_error")[0]["level"] == "ERROR"
    assert qlog.events("market.candle")[0]["level"] == "DEBUG"


def test_level_can_be_overridden_by_name_or_number(qlog) -> None:
    event(log, E.MARKET_DATA_LOADED, "a", level="warning")
    event(log, E.MARKET_DATA_LOADED, "b", level=logging.ERROR)
    assert [r["level"] for r in qlog.events("market.data_loaded")] == ["WARNING", "ERROR"]
    with pytest.raises(ValueError):
        event(log, E.MARKET_DATA_LOADED, "c", level="LOUD")


def test_disabled_levels_cost_nothing_and_write_nothing(configure_run) -> None:
    run = configure_run(config=quantlog.LoggingConfig(console="off", level="INFO"))
    event(log, E.MARKET_CANDLE, "candle")  # DEBUG
    assert run.events("market.candle") == []
