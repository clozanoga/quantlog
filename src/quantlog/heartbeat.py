"""
The liveness heartbeat.

A ``system.heartbeat`` record per interval, carrying the run's vital signs and
quantlog's own counters (records written, dropped, invalid, ledger failures,
queue depth). If the heart beats, the process was alive; an alert fires when a
live run misses two beats.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

_log = logging.getLogger("quantlog")


class Heartbeat:
    """
    A daemon thread writing one heartbeat per interval.

    Attributes:
        interval_s (float): Seconds between beats.
    """

    def __init__(self, interval_s: float, snapshot: Callable[[], dict[str, Any]] | None = None):
        self.interval_s = interval_s
        self._snapshot = snapshot
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="quantlog-heartbeat", daemon=True)

    def start(self) -> Heartbeat:
        """Start beating; the thread never blocks a clean exit."""
        self._thread.start()
        return self

    def beat(self) -> None:
        """Write one heartbeat now."""
        from .runtime import event, stats

        payload: dict[str, Any] = {"interval_s": self.interval_s, "quantlog": stats()}
        if self._snapshot is not None:
            try:
                payload.update(self._snapshot())
            except Exception as exc:  # a broken snapshot must not stop the heart
                payload["snapshot_error"] = f"{type(exc).__name__}: {exc}"
        event(_log, "system.heartbeat", "heartbeat", **payload)

    def stop(self) -> None:
        """Stop beating and wait for the thread."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=self.interval_s + 1)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.beat()
            except Exception:  # never let the heartbeat thread die
                logging.getLogger("quantlog").exception("heartbeat failed")
