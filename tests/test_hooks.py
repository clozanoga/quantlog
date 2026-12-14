from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import textwrap
import threading
import time
import warnings
from pathlib import Path

import quantlog
from quantlog import LoggingConfig


def test_an_uncaught_thread_exception_becomes_a_critical_record(configure_run) -> None:
    run = configure_run(install_hooks=True)

    def crash() -> None:
        raise ValueError("bad tick")

    thread = threading.Thread(target=crash, name="feed")
    thread.start()
    thread.join()
    record, = run.events("system.unhandled_exception")
    assert record["level"] == "CRITICAL"
    assert record["error"]["type"] == "ValueError"
    assert record["error"]["message"] == "bad tick"
    assert record["payload"]["where"] == "thread feed"


def test_the_main_thread_hook_records_and_keyboard_interrupt_passes_through(configure_run,
                                                                           capsys) -> None:
    run = configure_run(install_hooks=True)
    try:
        raise KeyError("k")
    except KeyError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
    assert run.events("system.unhandled_exception")[0]["error"]["type"] == "KeyError"
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert len(run.events("system.unhandled_exception")) == 1
    assert "KeyboardInterrupt" in capsys.readouterr().err


def test_hooks_are_put_back_on_shutdown(configure_run) -> None:
    before = (sys.excepthook, threading.excepthook)
    configure_run(install_hooks=True)
    assert sys.excepthook is not before[0]
    quantlog.shutdown()
    assert (sys.excepthook, threading.excepthook) == before


def test_warnings_become_records(configure_run) -> None:
    run = configure_run(install_hooks=True)
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn("old api", DeprecationWarning, stacklevel=1)
    assert any(r["logger"] == "py.warnings" and "old api" in r["msg"] for r in run.records)


def test_asyncio_callback_exceptions_become_records(configure_run) -> None:
    run = configure_run()

    async def main() -> None:
        quantlog.install_asyncio()
        loop = asyncio.get_running_loop()
        loop.call_soon(lambda: 1 / 0)
        await asyncio.sleep(0.01)

    asyncio.run(main())
    record, = run.events("system.unhandled_exception")
    assert record["error"]["type"] == "ZeroDivisionError"
    assert record["payload"]["where"].startswith("asyncio:")


def test_sigterm_drains_the_queue_and_exits_143(tmp_path: Path) -> None:
    script = textwrap.dedent(f"""
        import sys, time, quantlog
        quantlog.configure(service="svc", strategy="s", mode="paper", env="dev",
                           config=quantlog.LoggingConfig(console="off", dir={str(tmp_path)!r}))
        log = quantlog.get_logger("worker")
        for n in range(500):
            log.info("record %d", n)
        print("ready", flush=True)
        time.sleep(30)
    """)
    process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE,
                               text=True)
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=10) == 143
    records = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text()
               .splitlines()]
    events = [r["event"] for r in records]
    assert sum(1 for r in records if r["msg"].startswith("record ")) == 500
    assert events[-2:] == ["system.run_stopping", "system.run_stopped"]
    assert records[-1]["payload"]["dropped"] == 0


def test_heartbeat_beats_with_counters_and_snapshot(configure_run) -> None:
    run = configure_run()
    calls = iter([{"open_setups": 2}, RuntimeError("feed down")])

    def snapshot() -> dict:
        value = next(calls, {"open_setups": 0})
        if isinstance(value, Exception):
            raise value
        return value

    quantlog.start_heartbeat(interval_s=0.05, snapshot=snapshot)
    deadline = time.monotonic() + 5
    while len(run.events("system.heartbeat")) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    quantlog.shutdown()
    first, second = run.events("system.heartbeat")[:2]
    assert first["payload"]["open_setups"] == 2
    assert first["payload"]["quantlog"]["records"] >= 1
    assert second["payload"]["snapshot_error"] == "RuntimeError: feed down"


def test_start_heartbeat_needs_configure() -> None:
    import pytest

    with pytest.raises(quantlog.ConfigurationError):
        quantlog.start_heartbeat()


def test_default_config_object_is_reusable() -> None:
    assert LoggingConfig() == LoggingConfig()
