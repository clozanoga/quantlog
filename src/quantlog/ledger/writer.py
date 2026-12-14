"""
The trade ledger: books and records, written synchronously and durably.

Only ``live`` and ``paper`` runs write the shared ledger tree::

    {ledger_dir}/{mode}/{service}/{strategy}-{symbol}.jsonl

A backtest writes the same rows to ``{dir}/ledger.jsonl`` next to its log, so
it can be compared with live trading without ever being mixed into it; a test
run keeps them in memory. Each file has one writer, enforced by an exclusive
``flock``; ``ledger_seq`` continues across restarts, so a gap means a missing
row. Ledger files are never rotated or deleted by quantlog.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from ..envelope import LEDGER_FIELDS, encode, ordered
from ..errors import LedgerError, LedgerLockedError, LedgerModeError

SHARED_MODES = ("live", "paper")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class LedgerWriter:
    """
    One ledger file, appended to by this process only.

    Attributes:
        path (Path): The ledger file.
        ledger_seq (int): The last ``ledger_seq`` written to the file.
        repaired (bool): The file ended in a torn line, which was terminated.
    """

    def __init__(self, path: str | Path, *, fsync: bool = True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fsync = fsync
        self._lock = threading.Lock()
        self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o640)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self._fd)
            raise LedgerLockedError(
                f"{self.path} is already written by another process; run one process "
                f"per service, strategy and symbol") from exc
        self.ledger_seq, torn = _last_seq(self.path)
        self.repaired = torn
        if torn:
            # The last write never completed (the process died before fsync
            # returned); terminate it so every later row stays parseable.
            self._write(b"\n")

    def append(self, document: dict[str, Any]) -> int:
        """
        Append one row and sync it to disk before returning.

        Args:
            document: The row, without ``ledger_seq``.

        Returns:
            int: The row's ``ledger_seq``.

        Raises:
            LedgerError: The row could not be written.
        """
        with self._lock:
            seq = self.ledger_seq + 1
            row = dict(document)
            row["ledger_seq"] = seq
            data = (encode(ordered(row, LEDGER_FIELDS)) + "\n").encode("utf-8")
            try:
                self._write(data)
            except OSError as exc:
                raise LedgerError(f"cannot write {self.path}: {exc}") from exc
            self.ledger_seq = seq
            return seq

    def _write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(self._fd, view)
            view = view[written:]
        if self._fsync:
            os.fsync(self._fd)

    def close(self) -> None:
        """Release the lock and close the file."""
        with self._lock:
            if self._fd >= 0:
                try:
                    fcntl.flock(self._fd, fcntl.LOCK_UN)
                finally:
                    os.close(self._fd)
                    self._fd = -1


def _last_seq(path: Path) -> tuple[int, bool]:
    """Read the last ``ledger_seq`` of a file, and whether it ends in a torn line."""
    size = path.stat().st_size
    if size == 0:
        return 0, False
    window = 65536
    with open(path, "rb") as handle:
        while True:
            start = max(0, size - window)
            handle.seek(start)
            chunk = handle.read(size - start)
            torn = not chunk.endswith(b"\n")
            lines = chunk.split(b"\n")
            if torn:
                lines = lines[:-1]
            if start > 0:
                lines = lines[1:]  # the first line of the window may be cut
            for line in reversed(lines):
                try:
                    seq = json.loads(line).get("ledger_seq")
                except (ValueError, AttributeError):
                    continue
                if isinstance(seq, int):
                    return seq, torn
            if start == 0:
                return 0, torn
            window *= 4


class LedgerRouter:
    """
    Sends each ledger row to its file, by mode and symbol.

    Attributes:
        mode (str): The run's mode.
        rows (list): The rows kept in memory (test mode, or a backtest with no
            log folder).
    """

    def __init__(self, *, mode: str, service: str, strategy: str,
                 shared_root: str | Path | None, local_dir: str | Path | None,
                 fsync: bool = True):
        self.mode = mode
        self.service = service
        self.strategy = strategy
        self.shared_root = Path(shared_root).resolve() if shared_root else None
        self.rows: list[dict[str, Any]] = []
        self._fsync = fsync
        self._writers: dict[Path, LedgerWriter] = {}
        self._lock = threading.Lock()
        self._memory_seq = 0
        self.local_path: Path | None = None

        if mode == "backtest" and local_dir is not None:
            self.local_path = (Path(local_dir) / "ledger.jsonl").resolve()
            if self.shared_root is not None and self.local_path.is_relative_to(self.shared_root):
                raise LedgerModeError(
                    f"a backtest may not write inside the shared ledger tree "
                    f"{self.shared_root}; point [logging].dir elsewhere")

    @property
    def keeps_rows(self) -> bool:
        """False when rows are dropped: a live or paper run with no ``ledger_dir``."""
        return not (self.mode in SHARED_MODES and self.shared_root is None)

    def path_for(self, symbol: str | None) -> Path | None:
        """The file a row for ``symbol`` goes to; None when kept in memory or dropped."""
        if self.mode in SHARED_MODES:
            if self.shared_root is None:
                return None
            name = f"{_UNSAFE.sub('-', self.strategy)}-{_UNSAFE.sub('-', symbol or 'unknown')}"
            return self.shared_root / self.mode / _UNSAFE.sub("-", self.service) / f"{name}.jsonl"
        if self.mode == "backtest":
            return self.local_path
        return None

    def open(self, symbol: str | None) -> Path | None:
        """Open (and lock) the ledger of ``symbol`` now instead of at its first row."""
        path = self.path_for(symbol)
        if path is not None:
            self._writer(path)
        return path

    def write(self, document: dict[str, Any]) -> int | None:
        """
        Write one row.

        Returns:
            The row's ``ledger_seq``, or None when this run keeps no ledger.

        Raises:
            LedgerModeError: A non-live run tried to reach the shared tree.
            LedgerError: The row could not be written.
        """
        if document.get("mode") != self.mode:
            raise LedgerModeError("ledger rows must carry the run's own mode")
        path = self.path_for(document.get("symbol"))
        if path is None:
            if not self.keeps_rows:
                return None
            with self._lock:
                self._memory_seq += 1
                row = dict(document, ledger_seq=self._memory_seq)
                self.rows.append(ordered(row, LEDGER_FIELDS))
                return self._memory_seq
        if self.mode not in SHARED_MODES and self.shared_root is not None \
                and path.resolve().is_relative_to(self.shared_root):
            raise LedgerModeError(f"mode {self.mode!r} may not write {path}")
        return self._writer(path).append(document)

    def _writer(self, path: Path) -> LedgerWriter:
        with self._lock:
            writer = self._writers.get(path)
            if writer is None:
                writer = LedgerWriter(path, fsync=self._fsync)
                self._writers[path] = writer
            return writer

    def repaired_paths(self) -> list[Path]:
        """Files that ended in a torn line when opened."""
        return [writer.path for writer in self._writers.values() if writer.repaired]

    def close(self) -> None:
        """Close every open ledger file."""
        with self._lock:
            for writer in self._writers.values():
                writer.close()
            self._writers.clear()
