from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import quantlog
from quantlog import E, LoggingConfig, bind, event, get_logger, set_clock
from quantlog.validate import validate_files

log = get_logger("tests.runtime")


def test_seq_is_contiguous_across_threads(configure_run) -> None:
    run = configure_run(synchronous=False)
    barrier = threading.Barrier(8)

    def worker(index: int) -> None:
        barrier.wait()
        for number in range(200):
            event(log, E.MARKET_DATA_LOADED, "w%d n%d", index, number, worker=index)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    records = run.records
    seqs = sorted(record["seq"] for record in records)
    assert seqs == list(range(1, len(records) + 1))
    assert len(run.events("market.data_loaded")) == 1600


class _GatedSink:
    """Blocks the writer thread until released, so the queue fills up."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.records: list[dict[str, Any]] = []

    def write(self, document: dict[str, Any], line: str) -> None:
        self.gate.wait(5)
        self.records.append(document)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.gate.set()


def test_a_full_queue_drops_and_reports_and_seq_gaps_stay_explained(configure_run,
                                                                    tmp_path: Path) -> None:
    gated = _GatedSink()
    configure_run(synchronous=False, extra_sinks=[gated],
                  config=LoggingConfig(console="off", queue_size=5, dir=str(tmp_path)))
    for number in range(50):
        event(log, E.MARKET_DATA_LOADED, "n%d", number)
    gated.gate.set()
    assert quantlog.flush()
    dropped = quantlog.stats()["dropped"]
    assert dropped > 0
    reports = [r for r in gated.records if r["event"] == "system.records_dropped"]
    assert sum(r["payload"]["count"] for r in reports) == dropped
    quantlog.shutdown()
    report = validate_files([next(tmp_path.glob("*.jsonl"))])
    assert report.ok and report.gaps == []


def test_a_broken_sink_never_raises_into_the_caller(configure_run) -> None:
    class Broken:
        def write(self, document: dict[str, Any], line: str) -> None:
            raise OSError("disk full")

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

    run = configure_run(extra_sinks=[Broken()])
    event(log, E.MARKET_DATA_LOADED, "still fine")
    assert quantlog.stats()["log_errors"] >= 1
    assert run.events("market.data_loaded")  # the other sinks still got it


def test_bind_nests_and_restores(qlog) -> None:
    with bind(symbol="A", setup_id="S1"):
        with bind(symbol="B"):
            log.info("inner")
        log.info("outer")
    log.info("none")
    inner, outer, none = [r for r in qlog.records if r["logger"] == log.name]
    assert (inner["symbol"], inner["setup_id"]) == ("B", "S1")
    assert (outer["symbol"], outer["setup_id"]) == ("A", "S1")
    assert "symbol" not in none and "setup_id" not in none


def test_bind_is_per_thread(qlog) -> None:
    def other() -> None:
        log.info("other thread")

    with bind(symbol="MAIN"):
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    record, = [r for r in qlog.records if r["msg"] == "other thread"]
    assert "symbol" not in record


def test_event_ts_comes_from_the_call_then_bind_then_clock_then_wall_time(qlog) -> None:
    set_clock(lambda: datetime(2025, 1, 3, 9, tzinfo=UTC))
    log.info("clock")
    with bind(event_ts=1735898400000):
        log.info("bound")
        event(log, E.MARKET_DATA_LOADED, "explicit", event_ts="2025-01-03T11:00:00.000Z")
    set_clock(None)
    log.info("wall")
    clock, bound, explicit, wall = [r for r in qlog.records if r["logger"] == log.name]
    assert clock["event_ts"] == "2025-01-03T09:00:00.000Z"
    assert bound["event_ts"] == "2025-01-03T10:00:00.000Z"
    assert explicit["event_ts"] == "2025-01-03T11:00:00.000Z"
    assert wall["event_ts"] == wall["ts"]


def test_a_failing_clock_falls_back_to_wall_time(qlog) -> None:
    set_clock(lambda: 1 / 0)
    log.info("x")
    record = qlog.records[-1]
    assert record["event_ts"] == record["ts"]


def test_pre_v1_extra_style_calls_still_produce_v1_records(qlog) -> None:
    log.info("cancel", extra={"event": "trade.order_cancelled", "payload": {"order": 7},
                              "symbol": "SOL-USDT"})
    record = qlog.records[-1]
    assert (record["event"], record["domain"], record["symbol"]) == (
        "order.cancelled", "order", "SOL-USDT")
    assert record["payload"] == {"order": 7}


def test_messages_stay_on_one_line(qlog) -> None:
    log.info("first\nsecond")
    assert qlog.records[-1]["msg"] == "first\\nsecond"


def test_bad_format_arguments_do_not_lose_the_record(qlog) -> None:
    log.info("needs %s and %s", "one")
    assert qlog.records[-1]["msg"] == "needs %s and %s"


def test_payload_is_a_snapshot_taken_at_call_time(qlog) -> None:
    legs = [1, 2]
    event(log, E.MARKET_DATA_LOADED, "x", legs=legs)
    legs.append(3)
    assert qlog.records[-1]["payload"]["legs"] == [1, 2]


def test_events_before_configure_do_not_raise() -> None:
    event(log, "signal.made_up", "nobody listens")  # unconfigured: tagged, not raised
    assert quantlog.stats() == {}
