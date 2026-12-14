# Observability: Vector → Loki → Grafana

Every quantlog service writes JSON lines. Vector ships them to Loki, Grafana queries Loki.
On the VPS all three run next to the trading bots, capped by systemd so they cannot slow them.

```
service stdout ──► journald ──► Vector ──► Loki ◄── Grafana (localhost only, via SSH tunnel)
       (local test: JSONL files ──► Vector)
```

| File | What it is |
|---|---|
| `loki.yaml` | Loki, single process, filesystem storage, localhost only, 30-day retention |
| `vector/pipeline.yaml` | keeps quantlog records, sets labels, sends to Loki (disk buffer) |
| `vector/source-files.yaml` | source for a local test: JSONL files |
| `vector/source-journald.yaml` | source for the VPS: journald |
| `grafana/provisioning/datasources/loki.yaml` | the Loki data source |
| `systemd/` | `loki.service`, and drop-ins capping the packaged Vector and Grafana units |

Loki labels are `service`, `mode`, `env`, `level` (`LEDGER` for ledger rows) and `domain`: few
values each, as Loki needs. `run_id`, `symbol`, `setup_id` and `event` stay in the line; filter
them with `| json`. Loki's timestamp is the write time (`ts`); market time (`event_ts`) is in the
line, because a backtest's market time is months old and Loki refuses lines older than a week.

## Local test (no Docker)

```bash
mkdir -p ~/loki-test/{loki-data,vector-data} && cd ~/loki-test
```

**Loki.** Take the latest 3.x from <https://github.com/grafana/loki/releases>:

```bash
VER=3.5.0  # replace with the latest 3.x
curl -LO https://github.com/grafana/loki/releases/download/v$VER/loki-linux-amd64.zip && unzip loki-linux-amd64.zip
```

```bash
LOKI_DATA_DIR=~/loki-test/loki-data ./loki-linux-amd64 -config.file=$HOME/git-repos/quantlog/deploy/observability/loki.yaml -config.expand-env=true
```

`curl -s localhost:3100/ready` prints `ready` after about 15 s.

**Vector**, from its apt repository:

```bash
bash -c "$(curl -L https://setup.vector.dev)" && sudo apt-get install -y vector
```

```bash
cd ~/git-repos/quantlog/deploy/observability && VECTOR_DATA_DIR=~/loki-test/vector-data QUANTLOG_FILES="$HOME/git-repos/hedged-martingale-grid/outputs/backtests/**/*.jsonl" vector --config vector/pipeline.yaml --config vector/source-files.yaml
```

**Grafana**, from its apt repository:

```bash
sudo mkdir -p /etc/apt/keyrings && wget -q -O - https://apt.grafana.com/gpg.key | gpg --dearmor | sudo tee /etc/apt/keyrings/grafana.gpg > /dev/null
```

```bash
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" | sudo tee /etc/apt/sources.list.d/grafana.list && sudo apt-get update && sudo apt-get install -y grafana
```

```bash
sudo cp grafana/provisioning/datasources/loki.yaml /etc/grafana/provisioning/datasources/ && sudo systemctl start grafana-server
```

Open <http://localhost:3000> (`admin` / `admin`, then set a password). Run a backtest so there is
something to ship; Vector picks new files up by itself:

```bash
cd ~/git-repos/hedged-martingale-grid && .venv/bin/python -m trading.backtest --config config/AVAXUSDT.toml --data data/raw/avaxusdt_1m.csv --execution-timeframe 5m
```

To start over, stop Vector and Loki and empty `~/loki-test/vector-data` and `~/loki-test/loki-data`
(Vector remembers how far it read each file). To remove everything:
`sudo systemctl disable --now grafana-server` and delete `~/loki-test`.

## VPS install

As root, from a checkout of this repository:

```bash
useradd --system --no-create-home --shell /usr/sbin/nologin loki
```

```bash
install -m 755 loki-linux-amd64 /usr/local/bin/loki && install -D -m 644 deploy/observability/loki.yaml /etc/loki/loki.yaml
```

```bash
install -D -m 644 -t /etc/vector deploy/observability/vector/pipeline.yaml deploy/observability/vector/source-journald.yaml && usermod -aG systemd-journal vector
```

```bash
install -m 644 deploy/observability/grafana/provisioning/datasources/loki.yaml /etc/grafana/provisioning/datasources/
```

```bash
cp deploy/observability/systemd/loki.service /etc/systemd/system/ && cp -r deploy/observability/systemd/vector.service.d deploy/observability/systemd/grafana-server.service.d /etc/systemd/system/
```

```bash
systemctl daemon-reload && systemctl enable --now loki vector grafana-server
```

Reach Grafana through a tunnel, never a public port:

```bash
ssh -L 3000:localhost:3000 <vps>
```

The caps (`MemoryMax`, `CPUQuota`, and `CPUWeight=20` so the bots win any contention) are starting
points for a small VPS: Loki 512 MiB / 50 %, Grafana 256 MiB / 30 %, Vector 192 MiB / 25 %. Watch
`systemctl status loki` for OOM kills and `journalctl -u vector` for send errors in the first days.

## Queries

In Grafana → Explore → Loki:

| What | LogQL |
|---|---|
| One service | `{service="hedged-martingale-grid"}` |
| Errors, every service | `{level=~"ERROR\|CRITICAL"}` |
| Live only | `{mode="live", env="prod"}` |
| One event | `{service="hedged-martingale-grid"} \| json \| event="trade.position_lost"` |
| One setup's whole life | `{domain=~"order\|trade"} \| json \| setup_id="AVAX-USDT-SHORT-20250525T224000-25"` |
| Orders by role | `{domain="order"} \| json \| payload_role="rebalance"` |
| Events per minute | `sum by (event) (count_over_time({service="hedged-martingale-grid"} \| json [1m]))` |
| No heartbeat for 3 min (alert) | `absent_over_time({service="hedged-martingale-grid", mode="live"} \|= "system.heartbeat" [3m])` |
| Ledger rows | `{level="LEDGER"}` |

`| json` flattens nested keys with `_`: the payload's `role` is `payload_role`.
