from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import quantlog
from quantlog.events import registry
from quantlog.sinks import MemorySink


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No QUANTLOG_* leaks in, and every test ends unconfigured."""
    for key in list(os.environ):
        if key.startswith("QUANTLOG_"):
            monkeypatch.delenv(key)
    yield
    quantlog.shutdown(emit=False)
    registry.unregister_all()


class Run:
    """A configured run with a memory sink, for tests that need more than ``qlog``."""

    def __init__(self, sink: MemorySink, run_id: str):
        self.sink = sink
        self.run_id = run_id

    @property
    def records(self) -> list[dict[str, Any]]:
        quantlog.flush()
        return list(self.sink.records)

    def events(self, name: str) -> list[dict[str, Any]]:
        return [record for record in self.records if record["event"] == name]


@pytest.fixture
def configure_run(tmp_path: Path):
    """Configure a run with a memory sink; keyword arguments go to ``configure()``."""

    def _configure(**overrides: Any) -> Run:
        sink = MemorySink()
        arguments: dict[str, Any] = dict(
            service="svc", strategy="strat", mode="test", env="dev",
            config=quantlog.LoggingConfig(console="off"), install_hooks=False,
            handle_sigterm=False)
        arguments.update(overrides)
        arguments["extra_sinks"] = [sink, *arguments.get("extra_sinks", [])]
        return Run(sink, quantlog.configure(**arguments))

    return _configure
