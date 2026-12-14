from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

import quantlog
from quantlog import E, LoggingConfig, bind, event, get_logger
from quantlog.cli import main

log = get_logger("tests.cli")

# Lines as trend-following-strategies writes them today (pre-v1).
OLD_LOG = [
    {"ts": "2026-12-04T14:09:22.326Z", "run_id": "20261204-140921-21cf", "seq": 14,
     "level": "INFO", "logger": "fts.signals", "event": "signal.armed", "symbol": "",
     "setup_id": "", "msg": "T:1767268800000: LONG Donchian breakout",
     "payload": {"side": "LONG", "trigger": 104.0166259765625}},
    {"ts": "2026-12-04T14:09:22.327Z", "run_id": "20261204-140921-21cf", "seq": 15,
     "level": "INFO", "logger": "fts.trade", "event": "trade.order_cancelled",
     "symbol": "TEST-USDT", "setup_id": "TEST-USDT-1", "msg": "cancel", "payload": {}},
    {"ts": "2026-12-04T15:08:55.029Z", "run_id": "20261204-150854-ea66", "seq": 4,
     "level": "ERROR", "logger": "fts.system", "event": "system.strategy_error",
     "symbol": "SOL-USDT", "setup_id": "", "msg": "Backtesting failed", "payload": {},
     "exc": "Traceback (most recent call last):\n  File \"x\", line 1\n"
            "FileNotFoundError: Backtest data file not found"},
]
OLD_LEDGER = [
    {"ts": "2026-12-04T15:12:25.367Z", "run_id": "20261204-151224-7e9e",
     "event": "trade.entry_rested", "symbol": "SOL-USDT", "setup_id": "SOL-USDT-1",
     "msg": "rest", "payload": {"side": "LONG"}, "seq": 1},
    {"ts": "2026-12-04T15:12:26.000Z", "run_id": "20261204-151300-aaaa",
     "event": "trade.closed", "symbol": "SOL-USDT", "setup_id": "SOL-USDT-1",
     "msg": "close", "payload": {"realized_pnl_usdt": 1.5}, "seq": 1},
]


def _write(path: Path, documents: list[dict]) -> Path:
    path.write_text("".join(json.dumps(d) + "\n" for d in documents))
    return path


def _run_file(tmp_path: Path) -> Path:
    quantlog.configure(service="svc", strategy="s", mode="backtest", env="dev",
                       config=LoggingConfig(console="off", dir=str(tmp_path)),
                       install_hooks=False, handle_sigterm=False)
    with bind(symbol="SOL-USDT", setup_id="S1"):
        event(log, E.TRADE_CLOSED, "close", ledger=True, side="LONG", qty=1,
              entry_price=Decimal("100"), exit_price=Decimal("101"), fees_usdt=Decimal("0.1"),
              realized_pnl_usdt=Decimal("0.9"), reason="tp_exhausted")
    quantlog.shutdown()
    return next(tmp_path.glob("2*.jsonl"))


def test_validate_passes_real_output_and_fails_broken_lines(tmp_path: Path, capsys) -> None:
    good = _run_file(tmp_path)
    assert main(["validate", str(good), str(tmp_path / "ledger.jsonl")]) == 0
    assert "0 problems, 0 gaps: ok" in capsys.readouterr().out

    bad = _write(tmp_path / "bad.jsonl", OLD_LOG)
    assert main(["validate", str(bad)]) == 1
    assert "missing schema" in capsys.readouterr().out


def test_validate_reports_seq_gaps(tmp_path: Path, capsys) -> None:
    good = _run_file(tmp_path)
    lines = good.read_text().splitlines()
    gapped = tmp_path / "gapped.jsonl"
    gapped.write_text("\n".join([lines[0], *lines[2:]]) + "\n")
    assert main(["validate", str(gapped)]) == 1
    assert "1 records missing from seq, 0 reported dropped" in capsys.readouterr().out
    assert main(["validate", "--allow-gaps", str(gapped)]) == 0


def test_convert_turns_pre_v1_files_into_valid_v1(tmp_path: Path, capsys) -> None:
    old_log = _write(tmp_path / "app.jsonl", OLD_LOG)
    old_ledger = _write(tmp_path / "events.jsonl", OLD_LEDGER)
    arguments = ["--service", "trend-following", "--strategy", "donchian", "--env", "prod",
                 "--mode", "live"]
    assert main(["convert", str(old_log), str(tmp_path / "app.v1.jsonl"), *arguments]) == 0
    assert main(["convert", str(old_ledger), str(tmp_path / "events.v1.jsonl"),
                 *arguments]) == 0
    assert main(["validate", "--allow-gaps", str(tmp_path / "app.v1.jsonl"),
                 str(tmp_path / "events.v1.jsonl")]) == 0
    records = [json.loads(line) for line in (tmp_path / "app.v1.jsonl").read_text()
               .splitlines()]
    assert records[1]["event"] == "order.cancelled" and records[1]["domain"] == "order"
    assert "symbol" not in records[0]  # empty strings are dropped, not kept as ""
    assert records[2]["error"]["type"] == "FileNotFoundError"
    rows = [json.loads(line) for line in (tmp_path / "events.v1.jsonl").read_text()
            .splitlines()]
    assert [row["ledger_seq"] for row in rows] == [1, 2]
    assert "2 records converted" in capsys.readouterr().out


def test_ledger_rebuild_prints_setups_and_daily_pnl(tmp_path: Path, capsys) -> None:
    _run_file(tmp_path)
    assert main(["ledger", "rebuild", str(tmp_path / "ledger.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "S1" in out and "tp_exhausted" in out and "0.9" in out
    assert main(["ledger", "rebuild", "--json", str(tmp_path / "ledger.jsonl")]) == 0
    assert json.loads(capsys.readouterr().out)[0]["realized_pnl_usdt"] == "0.9"


def test_tail_prints_text_lines(tmp_path: Path, capsys) -> None:
    path = _run_file(tmp_path)
    assert main(["tail", "--event", "trade.closed", str(path)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "SOL-USDT trade.closed — close" in out[0]


def test_version_flag(capsys) -> None:
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "quantlog 1.0.0" in capsys.readouterr().out
