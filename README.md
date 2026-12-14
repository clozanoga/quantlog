# quantlog

One logging and trade-ledger format for every trading project: trend-following-strategies,
FollowerTradingSystem and hedged-martingale-grid.

Every process writes the same record envelope (v1), uses the same core event names and keeps
its ledger in the same format, so one log store (Loki) and one weekly report cover every
strategy. The design is in the "Shared logging package design" doc.

Standard library only at run time; Python 3.11+; Linux (the ledger uses `flock`).

## Install

```bash
uv add "quantlog @ git+ssh://git@github.com/<owner>/quantlog@v1.0.0"
```

## Use

Entry points (live runner, backtest CLI, report scripts) configure it once:

```python
import quantlog

quantlog.configure(
    service="trend-following",
    strategy="donchian",
    mode="live",                 # live | paper | backtest | test
    env="prod",                  # prod | demo | dev
    config=quantlog.LoggingConfig.from_toml("config/logging.toml"),
    config_files=["config/SOLUSDT.toml"],   # hashed into system.run_started
    symbols=["SOL-USDT"],                   # ledger opened and locked at startup
)
quantlog.register_events("trend-following", {"signal.breakout_confirmed": {"side", "trigger"}})
quantlog.start_heartbeat(snapshot=lambda: {"open_setups": len(book)})
```

Every other module gets a logger and writes events:

```python
from quantlog import E, bind, event, get_logger

log = get_logger(__name__)      # no side effects

with bind(symbol="SOL-USDT", setup_id=setup.id, event_ts=candle.close_time):
    event(log, E.TRADE_OPENED, "LONG opened at %s", entry,
          side="LONG", qty=qty, entry_price=entry, ledger=True)
```

Backtests set the simulated clock so every record carries market time:

```python
quantlog.configure(service="hedged-grid", strategy="martingale", mode="backtest", env="dev",
                   config=quantlog.LoggingConfig(dir=str(run_dir), console="off"))
quantlog.set_clock(lambda: sim_clock.now)
```

asyncio programs call `quantlog.install_asyncio()` once inside the running loop.

## What it guarantees

| Guarantee | How |
| --- | --- |
| No logging I/O on the trading thread | Records are built on the caller's thread, queued (10,000), and written by one writer thread |
| Every gap in `seq` is explained | Drops are counted and written as `system.records_dropped` |
| Backtests never touch the live ledger | Only `live` and `paper` write `{ledger_dir}/{mode}/{service}/{strategy}-{symbol}.jsonl` |
| One writer per ledger file | Exclusive `flock`; a second process fails at startup |
| Ledger rows survive a crash | `fsync` before `event()` returns; `ledger_seq` continues across restarts |
| Secrets never reach a file | Payload keys and `key=value` text masked before queueing |
| Crashes are recorded | `sys`, `threading` and asyncio hooks write `system.unhandled_exception` |
| `systemctl restart` loses nothing | SIGTERM writes `system.run_stopping`, drains the queue, exits 143 |
| Importing never writes files | `get_logger()` only returns a logger; nothing happens before `configure()` |

## Configuration

```toml
[logging]
level = "INFO"                       # QUANTLOG_LEVEL
console = "auto"                     # auto | text | json | off
dir = "/var/log/quant/{service}"     # per-run file; omit for none
max_file_mb = 200
retention_days = 14
heartbeat_interval_s = 60
queue_size = 10000
float_digits = 10

[logging.levels]
"trading.strategy.status" = "INFO"

[logging.redact]
keys = ["api_key", "secret", "signature", "token", "listenKey", "chat_id"]

[ledger]
dir = "/var/lib/quant/ledger"
```

Every key can be overridden with `QUANTLOG_<KEY>` (for example `QUANTLOG_LEDGER_DIR`).
In `prod`, `dir` and `ledger.dir` must be absolute.

## Testing your project

Installing quantlog adds the `qlog` pytest fixture. It configures a `test` run in memory; unknown
events and missing payload keys raise.

```python
def test_stop_moves_only_on_change(qlog, strategy):
    for _ in range(10):
        strategy.on_tick(price=52.1123)
    assert len(qlog.events("trade.stop_moved")) == 1
    qlog.assert_event("trade.stop_moved", symbol="SOL-USDT", new_stop=Decimal("52.1123"))
```

## Command line

```bash
quantlog validate logs/*.jsonl            # envelope v1 checks and seq gaps
quantlog tail -f /var/log/quant/trend-following/<run_id>.jsonl
quantlog ledger rebuild /var/lib/quant/ledger/live
quantlog convert old/app.jsonl new/app.jsonl --service trend-following --strategy donchian --env prod --mode live
```

## Shipping and querying logs

`deploy/observability/` has the Vector → Loki → Grafana configs and systemd units for the trading
host, plus a local test without Docker; see [its README](deploy/observability/README.md).

## Development

```bash
uv sync
uv run pytest
uv run ruff check
uv run mypy src
```
