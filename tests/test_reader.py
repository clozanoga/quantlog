from __future__ import annotations

import gzip
import json
from decimal import Decimal
from pathlib import Path

import quantlog
from quantlog import E, LoggingConfig, bind, event, get_logger
from quantlog.ledger import daily_pnl, iter_rows, rebuild, seq_gaps

log = get_logger("tests.reader")


def _setup(setup_id: str, day: str, pnl: str, fees: str) -> None:
    with bind(symbol="SOL-USDT", setup_id=setup_id):
        event(log, E.TRADE_OPENED, "open", ledger=True, event_ts=f"{day}T08:00:00.000Z",
              side="LONG", qty=Decimal("2"), entry_price=Decimal("100"))
        event(log, E.TRADE_TP_FILLED, "tp", ledger=True, event_ts=f"{day}T09:00:00.000Z",
              side="LONG", qty=Decimal("1"), price=Decimal("101"))
        event(log, E.TRADE_CLOSED, "close", ledger=True, event_ts=f"{day}T10:00:00.000Z",
              side="LONG", qty=Decimal("2"), entry_price=Decimal("100"),
              exit_price=Decimal("101.5"), fees_usdt=Decimal(fees),
              realized_pnl_usdt=Decimal(pnl), reason="tp_exhausted")


def _write_backtest_ledger(configure_run, folder: Path) -> Path:
    configure_run(mode="backtest", config=LoggingConfig(console="off", dir=str(folder)))
    _setup("S1", "2026-12-01", "2.4567", "0.1")
    _setup("S2", "2026-12-01", "-0.4567", "0.1")
    _setup("S3", "2026-12-02", "1.00", "0.05")
    with bind(symbol="SOL-USDT", setup_id="S4"):
        event(log, E.TRADE_OPENED, "open", ledger=True, event_ts="2026-12-03T08:00:00.000Z",
              side="SHORT", qty=Decimal("1"), entry_price=Decimal("99"))
    quantlog.shutdown()
    return folder / "ledger.jsonl"


def test_rebuild_reconstructs_setups_and_exact_pnl(configure_run, tmp_path: Path) -> None:
    path = _write_backtest_ledger(configure_run, tmp_path)
    setups = rebuild([path])
    assert [s.setup_id for s in setups] == ["S1", "S2", "S3", "S4"]
    first = setups[0]
    assert (first.side, first.opened_at, first.closed_at, first.close_reason) == (
        "LONG", "2026-12-01T08:00:00.000Z", "2026-12-01T10:00:00.000Z", "tp_exhausted")
    assert first.realized_pnl_usdt == Decimal("2.4567")
    assert len(first.rows) == 3
    assert not setups[3].is_closed and setups[3].side == "SHORT"
    assert daily_pnl(setups) == {"2026-12-01": Decimal("2.0000"),
                                 "2026-12-02": Decimal("1.00")}


def test_rebuild_reads_folders_and_gzip_and_reports_bad_lines(configure_run,
                                                             tmp_path: Path) -> None:
    path = _write_backtest_ledger(configure_run, tmp_path / "run")
    archive = tmp_path / "archive" / "2025.jsonl.gz"
    archive.parent.mkdir()
    with gzip.open(archive, "wt", encoding="utf-8") as handle:
        handle.write(path.read_text().replace("SOL-USDT", "XRP-USDT").replace('"S', '"X'))
        handle.write("not json\n")
    errors: list[str] = []
    setups = rebuild([path, tmp_path / "archive"], errors=errors)
    assert len(setups) == 8
    assert len(errors) == 1 and "2025.jsonl.gz:" in errors[0]


def test_seq_gaps_finds_missing_rows(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    path.write_text("".join(json.dumps({"ledger_seq": n}) + "\n" for n in (1, 2, 5, 6, 9)))
    assert seq_gaps(path) == [(3, 4), (7, 8)]
    assert list(iter_rows([path]))[2] == {"ledger_seq": 5}


def test_rebuild_accepts_rows_in_memory(qlog) -> None:
    _setup("M1", "2026-12-05", "3", "0.2")
    setup, = rebuild(rows=qlog.ledger)
    assert setup.realized_pnl_usdt == Decimal("3") and setup.fees_usdt == Decimal("0.2")
