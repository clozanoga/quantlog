"""The JSON Schemas, the stdlib validator and real output must agree."""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from importlib import resources
from pathlib import Path

import jsonschema
import pytest

import quantlog
from quantlog import E, LoggingConfig, bind, event, get_logger
from quantlog.validate import check

log = get_logger("tests.schema")


def _schema(name: str) -> dict:
    return json.loads(resources.files("quantlog").joinpath("schema", name).read_text())


RECORD_SCHEMA = _schema("envelope-v1.json")
LEDGER_SCHEMA = _schema("ledger-v1.json")


@pytest.fixture(scope="module")
def output(tmp_path_factory) -> tuple[list[dict], list[dict]]:
    folder = tmp_path_factory.mktemp("run")
    quantlog.configure(service="svc", strategy="s", mode="backtest", env="dev",
                       config=LoggingConfig(console="off", dir=str(folder)),
                       install_hooks=False, handle_sigterm=False)
    with bind(symbol="SOL-USDT", setup_id="S1", order_id=12345):
        event(log, E.TRADE_OPENED, "open", ledger=True, side="LONG", qty=Decimal("1"),
              entry_price=Decimal("100.5"))
        event(log, E.ORDER_FILLED, "fill", ledger=True, side="BUY", role="entry",
              qty=Decimal("1"), price=Decimal("100.5"), fees_usdt=Decimal("0.05"))
    log.info("plain line\nwith newline")
    try:
        raise ValueError("x")
    except ValueError:
        log.exception("failed")
    quantlog.shutdown()
    records = [json.loads(line) for line in next(folder.glob("2*.jsonl")).read_text()
               .splitlines()]
    rows = [json.loads(line) for line in (folder / "ledger.jsonl").read_text().splitlines()]
    return records, rows


def test_real_records_pass_both_validators(output) -> None:
    records, rows = output
    assert len(records) >= 5 and len(rows) == 2
    for record in records:
        jsonschema.validate(record, RECORD_SCHEMA)
        assert check(record) == []
    for row in rows:
        jsonschema.validate(row, LEDGER_SCHEMA)
        assert check(row) == []


MUTATIONS = [
    lambda d: d.pop("run_id"),
    lambda d: d.update(ts="2026-12-14 09:00:00"),
    lambda d: d.update(schema=2),
    lambda d: d.update(mode="production"),
    lambda d: d.update(env="staging"),
    lambda d: d.update(pid=-1),
    lambda d: d.update(level="TRACE"),
    lambda d: d.update(msg="two\nlines"),
    lambda d: d.update(payload=[1]),
    lambda d: d.update(unexpected=True),
    lambda d: d.update(symbol=""),
    lambda d: d.update(event="TradeOpened"),
    lambda d: d.update(domain="billing"),
]


@pytest.mark.parametrize("mutate", MUTATIONS)
def test_both_validators_reject_the_same_broken_records(output, mutate) -> None:
    record = copy.deepcopy(output[0][1])
    mutate(record)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(record, RECORD_SCHEMA)
    assert check(record) != []


def test_stdlib_validator_also_catches_what_a_schema_cannot(output) -> None:
    record = copy.deepcopy(output[0][1])
    record["event"] = "trade.invented"
    assert check(record) == ["unknown event 'trade.invented'"]
    assert check(record, allow_unknown=True) == []
    record["domain"] = "order"
    assert check(record, allow_unknown=True) == [
        "domain 'order' does not match event 'trade.invented'"]


def test_ledger_rows_must_name_a_symbol(output) -> None:
    row = copy.deepcopy(output[1][0])
    row.pop("symbol")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(row, LEDGER_SCHEMA)
    assert check(row) == ["missing symbol"]


def test_schema_files_ship_inside_the_package() -> None:
    folder = Path(str(resources.files("quantlog").joinpath("schema")))
    assert sorted(p.name for p in folder.glob("*.json")) == ["envelope-v1.json",
                                                            "ledger-v1.json"]
