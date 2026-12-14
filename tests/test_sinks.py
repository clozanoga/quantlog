from __future__ import annotations

import gzip
import io
import json
import os
import time
from pathlib import Path

from quantlog.formatters import text_line
from quantlog.sinks import FileSink, StreamSink, cleanup


def test_the_run_file_rolls_into_gzip_parts(tmp_path: Path) -> None:
    sink = FileSink(tmp_path, "run1", max_bytes=200)
    for number in range(20):
        sink.write({}, json.dumps({"n": number, "pad": "x" * 40}))
    sink.close()
    parts = sorted(tmp_path.glob("run1.*.jsonl.gz"))
    assert parts and parts[0].name == "run1.001.jsonl.gz"
    numbers = []
    for part in parts:
        with gzip.open(part, "rt") as handle:
            numbers += [json.loads(line)["n"] for line in handle]
    current = (tmp_path / "run1.jsonl").read_text().splitlines()
    numbers += [json.loads(line)["n"] for line in current]
    assert numbers == list(range(20))


def test_cleanup_deletes_old_logs_but_never_ledgers(tmp_path: Path) -> None:
    old = time.time() - 30 * 86400
    for name in ("old.jsonl", "old.001.jsonl.gz", "ledger.jsonl", "notes.txt"):
        path = tmp_path / name
        path.write_text("x")
        os.utime(path, (old, old))
    (tmp_path / "new.jsonl").write_text("x")
    assert cleanup(tmp_path, 14) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger.jsonl", "new.jsonl",
                                                          "notes.txt"]
    assert cleanup(tmp_path / "missing", 14) == 0


def test_stream_sink_writes_json_or_text() -> None:
    document = {"ts": "2026-12-14T09:00:00.000Z", "level": "INFO", "logger": "a.b",
                "symbol": "SOL-USDT", "event": "trade.opened", "msg": "LONG opened",
                "payload": {"qty": 1}}
    json_stream, text_stream = io.StringIO(), io.StringIO()
    StreamSink(json_stream, "json").write(document, '{"line":1}')
    StreamSink(text_stream, "text").write(document, '{"line":1}')
    assert json_stream.getvalue() == '{"line":1}\n'
    assert text_stream.getvalue() == (
        '2026-12-14T09:00:00.000Z INFO    [a.b] SOL-USDT trade.opened — LONG opened {"qty":1}\n')


def test_text_line_appends_the_traceback() -> None:
    line = text_line({"ts": "t", "level": "ERROR", "logger": "x", "event": "log", "msg": "m",
                      "payload": {}, "error": {"stack": "Traceback...\nValueError: v\n"}})
    assert line == "t ERROR   [x] — m\nTraceback...\nValueError: v"
