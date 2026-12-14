from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

import quantlog
from quantlog import (
    E,
    EventValidationError,
    LedgerError,
    LedgerLockedError,
    LedgerModeError,
    LoggingConfig,
    bind,
    event,
    get_logger,
)
from quantlog.ledger import LedgerWriter
from quantlog.ledger.writer import LedgerRouter

log = get_logger("tests.ledger")


def _open_trade(**overrides) -> None:
    payload = dict(side="LONG", qty=Decimal("12"), entry_price=Decimal("211.5093"))
    payload.update(overrides)
    with bind(symbol="SOL-USDT", setup_id="SOL-1"):
        event(log, E.TRADE_OPENED, "opened", ledger=True, **payload)


def _live(configure_run, tmp_path: Path, **extra):
    return configure_run(mode="live", env="prod", config=LoggingConfig(
        console="off", ledger_dir=str(tmp_path / "ledger")), **extra)


def test_live_rows_go_to_the_shared_tree_synced_before_returning(
        configure_run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))
    _live(configure_run, tmp_path, symbols=["SOL-USDT"])
    path = tmp_path / "ledger" / "live" / "svc" / "strat-SOL-USDT.jsonl"
    assert path.exists()  # opened and locked at startup
    _open_trade()
    row, = [json.loads(line) for line in path.read_text().splitlines()]
    assert synced
    assert (row["ledger_seq"], row["event"], row["mode"], row["setup_id"]) == (
        1, "trade.opened", "live", "SOL-1")
    assert row["payload"]["entry_price"] == 211.5093
    assert "seq" not in row and "level" not in row
    assert quantlog.stats()["ledger_rows"] == 1


def test_a_second_writer_on_the_same_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    first = LedgerWriter(path)
    with pytest.raises(LedgerLockedError, match="already written by another process"):
        LedgerWriter(path)
    first.close()
    LedgerWriter(path).close()  # free again once closed


def test_a_second_process_fails_at_startup(configure_run, tmp_path: Path) -> None:
    held = LedgerWriter(tmp_path / "ledger" / "live" / "svc" / "strat-SOL-USDT.jsonl")
    try:
        with pytest.raises(LedgerLockedError):
            _live(configure_run, tmp_path, symbols=["SOL-USDT"])
        assert not quantlog.is_configured()
    finally:
        held.close()


def test_ledger_seq_continues_across_restarts(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    writer = LedgerWriter(path)
    assert [writer.append({"event": "trade.opened"}) for _ in range(3)] == [1, 2, 3]
    writer.close()
    writer = LedgerWriter(path)
    assert writer.append({"event": "trade.closed"}) == 4
    writer.close()


def test_a_torn_last_line_is_terminated_and_numbering_continues(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    path.write_text('{"ledger_seq":1,"event":"a"}\n{"ledger_seq":2,"ev')
    writer = LedgerWriter(path)
    assert writer.repaired
    assert writer.append({"event": "b"}) == 2
    writer.close()
    lines = path.read_text().splitlines()
    assert lines[1] == '{"ledger_seq":2,"ev'
    assert json.loads(lines[2])["ledger_seq"] == 2


def test_finding_the_last_seq_reads_past_a_long_tail(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    path.write_text('{"ledger_seq":7}\n' + ("x" * 200_000) + "\n")
    writer = LedgerWriter(path)
    assert writer.ledger_seq == 7
    writer.close()


def test_backtests_write_next_to_their_log_never_to_the_shared_tree(configure_run,
                                                                    tmp_path: Path) -> None:
    configure_run(mode="backtest", config=LoggingConfig(
        console="off", dir=str(tmp_path / "run"), ledger_dir=str(tmp_path / "ledger")))
    _open_trade()
    quantlog.shutdown()
    assert json.loads((tmp_path / "run" / "ledger.jsonl").read_text())["mode"] == "backtest"
    assert not (tmp_path / "ledger").exists()


def test_a_backtest_log_folder_inside_the_shared_tree_is_refused(configure_run,
                                                                 tmp_path: Path) -> None:
    with pytest.raises(LedgerModeError, match="may not write inside the shared ledger"):
        configure_run(mode="backtest", config=LoggingConfig(
            console="off", dir=str(tmp_path / "ledger" / "bt"),
            ledger_dir=str(tmp_path / "ledger")))


def test_the_router_refuses_rows_of_another_mode(tmp_path: Path) -> None:
    router = LedgerRouter(mode="backtest", service="s", strategy="t",
                          shared_root=tmp_path / "ledger", local_dir=None)
    with pytest.raises(LedgerModeError):
        router.write({"mode": "live", "symbol": "X"})


def test_test_mode_keeps_rows_in_memory(qlog) -> None:
    _open_trade()
    row, = qlog.ledger
    assert (row["ledger_seq"], row["symbol"], row["event"]) == (1, "SOL-USDT", "trade.opened")


def test_only_trading_domains_go_to_the_ledger(qlog) -> None:
    with pytest.raises(EventValidationError, match="the ledger takes only"):
        event(log, E.MARKET_DATA_LOADED, "x", ledger=True)


def test_live_without_a_ledger_dir_warns_and_keeps_nothing(configure_run) -> None:
    run = configure_run(mode="live", env="prod")
    _open_trade()
    assert any("ledger rows of this live run are not kept" in r["msg"] for r in run.records)
    assert quantlog.stats()["ledger_rows"] == 0


def test_a_failed_ledger_write_is_critical_but_never_raises_in_prod(
        configure_run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _live(configure_run, tmp_path)

    def fail(self, document):
        raise LedgerError("disk full")

    monkeypatch.setattr(LedgerWriter, "append", fail)
    _open_trade()
    failure, = run.events("system.ledger_write_failed")
    assert failure["level"] == "CRITICAL"
    assert failure["payload"]["failed_event"] == "trade.opened"
    assert run.events("trade.opened")  # the log record is still written
    assert quantlog.stats()["ledger_failures"] == 1


def test_a_repaired_ledger_is_reported_at_startup(configure_run, tmp_path: Path) -> None:
    path = tmp_path / "ledger" / "live" / "svc" / "strat-SOL-USDT.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text('{"ledger_seq":1}\n{"ledger_')
    run = _live(configure_run, tmp_path, symbols=["SOL-USDT"])
    repaired, = run.events("system.ledger_repaired")
    assert repaired["payload"]["path"] == str(path.resolve())


def test_ledger_rows_are_written_even_when_the_log_level_hides_them(configure_run,
                                                                    tmp_path: Path) -> None:
    run = configure_run(mode="live", env="prod", config=LoggingConfig(
        console="off", level="ERROR", ledger_dir=str(tmp_path / "ledger")))
    _open_trade()
    assert run.events("trade.opened") == []
    assert quantlog.stats()["ledger_rows"] == 1
