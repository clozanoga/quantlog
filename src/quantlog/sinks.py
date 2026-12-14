"""
Where records are written: a stream (stdout under systemd, read by journald),
the per-run file, or memory (tests).

Every sink takes every record; the writer thread is the only caller, so sinks
need no locking. The per-run file has one writer by construction (its name is
the run id), which is what makes its size rotation safe.
"""

from __future__ import annotations

import gzip
import os
import shutil
import time
from pathlib import Path
from typing import IO, Any, Protocol

from .formatters import text_line


class Sink(Protocol):
    """A destination for encoded records."""

    def write(self, document: dict[str, Any], line: str) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


class StreamSink:
    """JSON lines or text lines to a stream (stdout by default)."""

    def __init__(self, stream: IO[str], fmt: str = "json"):
        self.stream = stream
        self.fmt = fmt

    def write(self, document: dict[str, Any], line: str) -> None:
        self.stream.write((line if self.fmt == "json" else text_line(document)) + "\n")
        self.stream.flush()

    def flush(self) -> None:
        self.stream.flush()

    def close(self) -> None:
        self.flush()


class FileSink:
    """
    The per-run JSONL file ``{dir}/{run_id}.jsonl``.

    When it passes ``max_bytes`` it is gzipped to ``{run_id}.{part:03d}.jsonl.gz``
    and a fresh file is started.
    """

    def __init__(self, directory: str | Path, run_id: str, max_bytes: int):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / f"{run_id}.jsonl"
        self.run_id = run_id
        self.max_bytes = max_bytes
        self._part = 0
        self._handle: IO[str] = open(self.path, "a", encoding="utf-8")
        self._size = self.path.stat().st_size

    def write(self, document: dict[str, Any], line: str) -> None:
        data = line + "\n"
        self._handle.write(data)
        self._handle.flush()
        self._size += len(data.encode("utf-8"))
        if self._size >= self.max_bytes:
            self._roll()

    def _roll(self) -> None:
        self._handle.close()
        self._part += 1
        target = self.directory / f"{self.run_id}.{self._part:03d}.jsonl.gz"
        with open(self.path, "rb") as source, gzip.open(target, "wb") as compressed:
            shutil.copyfileobj(source, compressed)
        os.remove(self.path)
        self._handle = open(self.path, "a", encoding="utf-8")
        self._size = 0

    def flush(self) -> None:
        if not self._handle.closed:
            self._handle.flush()

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.close()


class MemorySink:
    """Keeps every record in a list (the ``qlog`` test fixture)."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.lines: list[str] = []

    def write(self, document: dict[str, Any], line: str) -> None:
        self.records.append(document)
        self.lines.append(line)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


def cleanup(directory: str | Path, retention_days: float, *, now: float | None = None) -> int:
    """
    Delete log files in ``directory`` older than ``retention_days``.

    Only ``*.jsonl`` and ``*.jsonl.gz`` files are touched, and never one with
    "ledger" in its name (a backtest keeps its ledger next to its log).

    Returns:
        int: How many files were deleted.
    """
    folder = Path(directory)
    if not folder.is_dir():
        return 0
    limit = (now if now is not None else time.time()) - retention_days * 86400
    removed = 0
    for path in list(folder.glob("*.jsonl")) + list(folder.glob("*.jsonl.gz")):
        if "ledger" in path.name:
            continue
        try:
            if path.stat().st_mtime < limit:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed
