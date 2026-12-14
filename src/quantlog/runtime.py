"""
The logging runtime: ``configure()``, ``event()``, ``flush()``, ``shutdown()``.

Every record is built on the calling thread (so it sees that thread's bound
context and a snapshot of its payload), gets its ``seq`` there, and is put on a
bounded queue. One writer thread encodes records and writes them to the sinks,
so call sites never wait on I/O. Ledger rows skip the queue: they are on disk
before ``event()`` returns.

When the queue is full, DEBUG and INFO records are dropped at once and
WARNING and above wait up to 50 ms; each drop is counted and reported as
``system.records_dropped``, so a gap in ``seq`` is always explained.
"""

from __future__ import annotations

import atexit
import hashlib
import itertools
import logging
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from . import context, hooks
from .config import LoggingConfig, expand
from .envelope import (
    ENVS,
    MODES,
    RECORD_FIELDS,
    RESERVED_KEYS,
    SCHEMA_VERSION,
    encode,
    iso_utc,
    ordered,
    sanitize,
    to_iso,
)
from .errors import ConfigurationError, EventValidationError, LedgerError
from .events.core import LEDGER_DOMAINS
from .events.registry import PLAIN_EVENT, problems, resolve
from .heartbeat import Heartbeat
from .ledger.writer import SHARED_MODES, LedgerRouter
from .redact import Redactor
from .sinks import FileSink, MemorySink, Sink, StreamSink, cleanup

__version__ = "1.0.0"

_log = logging.getLogger("quantlog")
_STOP = object()
_WAIT_S = 0.05


class _Flush:
    __slots__ = ("done",)

    def __init__(self) -> None:
        self.done = threading.Event()


@dataclass
class Stats:
    """quantlog's own counters, reported in every heartbeat."""

    started: float = field(default_factory=time.monotonic)
    records: int = 0
    dropped: int = 0
    invalid: int = 0
    log_errors: int = 0
    ledger_rows: int = 0
    ledger_failures: int = 0
    unreported_drops: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, name: str, amount: int = 1) -> None:
        with self.lock:
            setattr(self, name, getattr(self, name) + amount)


class QuantHandler(logging.Handler):
    """The one handler quantlog puts on the root logger."""

    def __init__(self, runtime: Runtime):
        super().__init__()
        self.runtime = runtime

    def emit(self, record: logging.LogRecord) -> None:
        try:
            document = self.runtime.build(record)
        except Exception:
            self.handleError(record)
            return
        self.runtime.submit(document, record.levelno)

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 (stdlib name)
        # Logging must never raise into trading code: count it, the heartbeat reports it.
        self.runtime.stats.add("log_errors")


class Runtime:
    """Everything a configured process logs through."""

    def __init__(self, config: LoggingConfig, sinks: list[Sink], ledger: LedgerRouter,
                 *, synchronous: bool):
        self.config = config
        self.sinks = sinks
        self.ledger = ledger
        self.synchronous = synchronous
        self.stats = Stats()
        self.redactor = Redactor(config.redact_keys)
        self.handler = QuantHandler(self)
        self.heartbeats: list[Heartbeat] = []
        self.file_path: Path | None = None
        self.saved_levels: dict[str, int] = {}
        self._seq = itertools.count(1)
        self._seq_lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=config.queue_size)
        self._thread: threading.Thread | None = None
        if not synchronous:
            self._thread = threading.Thread(target=self._run, name="quantlog-writer",
                                            daemon=True)
            self._thread.start()

    # -- building records (calling thread) ---------------------------------

    def next_seq(self) -> int:
        with self._seq_lock:
            return next(self._seq)

    def build(self, record: logging.LogRecord) -> dict[str, Any]:
        """Turn a LogRecord into an envelope document, on the calling thread."""
        identity = context.identity()
        ts = iso_utc(record.created)
        details = record.__dict__.get("ql")
        flags: dict[str, Any] = {}
        if details is not None:
            name = details["event"]
            payload = details["payload"]
            symbol, setup_id, order_id = (details["symbol"], details["setup_id"],
                                          details["order_id"])
            market_time = details["event_ts"]
            flags.update(details["flags"])
        else:
            bound = context.current()
            legacy = record.__dict__.get("event")
            if isinstance(legacy, str) and legacy:
                # Pre-v1 call sites: logger.log(..., extra={"event": ..., "payload": ...}).
                name, _ = resolve(legacy)
                raw = record.__dict__.get("payload")
                payload = sanitize(raw if isinstance(raw, dict) else {},
                                   float_digits=self.config.float_digits)
            else:
                name, payload = PLAIN_EVENT, {}
            symbol = record.__dict__.get("symbol") or bound.get("symbol")
            setup_id = record.__dict__.get("setup_id") or bound.get("setup_id")
            order_id = bound.get("order_id")
            market_time = bound.get("event_ts")
            if market_time is None:
                market_time = _clock_now()
        try:
            event_ts = to_iso(market_time) if market_time is not None else ts
        except (TypeError, ValueError, OverflowError):
            event_ts = ts
            flags.setdefault("payload_warnings", []).append(
                f"event_ts: cannot read {market_time!r}")

        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        message = self.redactor.text(message.replace("\r", "").replace("\n", "\\n"))

        document: dict[str, Any] = {
            "ts": ts, "event_ts": event_ts, "schema": SCHEMA_VERSION,
            "service": identity.service, "strategy": identity.strategy, "env": identity.env,
            "mode": identity.mode, "host": identity.host, "pid": identity.pid,
            "version": identity.version, "run_id": identity.run_id, "seq": self.next_seq(),
            "level": record.levelname, "logger": record.name, "event": name,
            "domain": name.split(".", 1)[0] if "." in name else PLAIN_EVENT,
        }
        if symbol:
            document["symbol"] = symbol
        if setup_id:
            document["setup_id"] = setup_id
        if order_id:
            document["order_id"] = str(order_id)
        document["msg"] = message
        document["payload"] = self.redactor.payload(payload)
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc, _ = record.exc_info
            formatter = logging.Formatter()
            document["error"] = {
                "type": f"{exc_type.__module__}.{exc_type.__qualname__}"
                if exc_type.__module__ != "builtins" else exc_type.__qualname__,
                "message": self.redactor.text(str(exc)),
                "stack": self.redactor.text(formatter.formatException(record.exc_info)),
            }
        document.update(flags)
        return document

    def internal(self, name: str, level: int, message: str, **payload: Any) -> dict[str, Any]:
        """Build a record that quantlog itself writes (from the writer thread)."""
        record = logging.LogRecord("quantlog", level, __file__, 0, message, None, None)
        record.__dict__["ql"] = {"event": name, "payload": payload, "symbol": None,
                                 "setup_id": None, "order_id": None, "event_ts": None,
                                 "flags": {}}
        return self.build(record)

    # -- writing records ------------------------------------------------------

    def submit(self, document: dict[str, Any], levelno: int) -> None:
        """Queue a record, or write it at once in synchronous mode."""
        if self.synchronous:
            with self._dispatch_lock:
                self.dispatch(document)
            return
        try:
            self._queue.put_nowait(document)
            return
        except queue.Full:
            pass
        if levelno >= logging.WARNING:
            try:
                self._queue.put(document, timeout=_WAIT_S)
                return
            except queue.Full:
                pass
        self.stats.add("dropped")
        self.stats.add("unreported_drops")

    def dispatch(self, document: dict[str, Any]) -> None:
        """Encode one record and write it to every sink (writer thread)."""
        self._write(document)
        if self.stats.unreported_drops:
            with self.stats.lock:
                count, self.stats.unreported_drops = self.stats.unreported_drops, 0
            self._write(self.internal(
                "system.records_dropped", logging.WARNING,
                f"{count} records dropped: the log queue was full",
                count=count, total=self.stats.dropped, queue_size=self.config.queue_size))

    def _write(self, document: dict[str, Any]) -> None:
        try:
            line = encode(ordered(document, RECORD_FIELDS))
        except Exception as exc:
            self.stats.add("log_errors")
            document = dict(document, payload={"unencodable": repr(exc)})
            line = encode(ordered(document, RECORD_FIELDS))
        for sink in self.sinks:
            try:
                sink.write(document, line)
            except Exception:
                self.stats.add("log_errors")
        self.stats.add("records")

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is _STOP:
                return
            if isinstance(item, _Flush):
                for sink in self.sinks:
                    try:
                        sink.flush()
                    except Exception:
                        self.stats.add("log_errors")
                item.done.set()
                continue
            try:
                self.dispatch(item)
            except Exception:
                self.stats.add("log_errors")

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until every queued record is written; False on timeout."""
        if self.synchronous or self._thread is None or not self._thread.is_alive():
            return True
        marker = _Flush()
        try:
            self._queue.put(marker, timeout=timeout)
        except queue.Full:
            return False
        return marker.done.wait(timeout)

    def close(self, timeout: float = 5.0) -> None:
        """Drain the queue, stop the writer and close every sink and ledger."""
        if self._thread is not None and self._thread.is_alive():
            try:
                self._queue.put(_STOP, timeout=timeout)
            except queue.Full:
                pass
            self._thread.join(timeout)
        for sink in self.sinks:
            try:
                sink.close()
            except Exception:
                pass
        self.ledger.close()

    def snapshot(self) -> dict[str, Any]:
        with self.stats.lock:
            return {
                "records": self.stats.records, "dropped": self.stats.dropped,
                "invalid": self.stats.invalid, "log_errors": self.stats.log_errors,
                "ledger_rows": self.stats.ledger_rows,
                "ledger_failures": self.stats.ledger_failures,
                "queue_depth": self._queue.qsize(),
                "uptime_s": round(time.monotonic() - self.stats.started, 1),
            }


_runtime: Runtime | None = None
_state_lock = threading.RLock()
_atexit_registered = False


def _clock_now() -> Any:
    clock = context.clock()
    if clock is None:
        return None
    try:
        return clock()
    except Exception:
        return None


# -- public API ---------------------------------------------------------------

def configure(*, service: str, strategy: str, mode: str, env: str,
              config: LoggingConfig | None = None, version: str | None = None,
              config_files: Iterable[str | Path] = (), symbols: Iterable[str] = (),
              stream: IO[str] | None = None, handle_sigterm: bool = True,
              install_hooks: bool = True, synchronous: bool | None = None,
              extra_sinks: Iterable[Sink] = ()) -> str:
    """
    Configure logging for this process. Call it once, from the entry point.

    Calling it again replaces the previous configuration; handlers are never
    stacked. Library code never calls it.

    Args:
        service: The project, e.g. ``"trend-following"``.
        strategy: The strategy within it, e.g. ``"donchian"``.
        mode: ``live``, ``paper``, ``backtest`` or ``test``.
        env: ``prod``, ``demo`` or ``dev``.
        config: Settings; None uses the defaults of ``env`` and ``mode``.
            ``QUANTLOG_*`` environment variables override them either way.
        version: The service's version; None uses the git commit of the
            working directory.
        config_files: Files whose SHA-256 goes into ``system.run_started``.
        symbols: Symbols this process trades; their ledger files are opened
            and locked now, so a second process fails at startup.
        stream: The console stream (default ``sys.stdout``).
        handle_sigterm: Drain and exit cleanly on SIGTERM (main thread only).
        install_hooks: Report uncaught exceptions and warnings.
        synchronous: Write records on the calling thread (default: only in
            ``test`` mode).
        extra_sinks: More sinks, e.g. a ``MemorySink``.

    Returns:
        str: The run id on every record of this process.

    Raises:
        ConfigurationError: A setting is invalid.
        LedgerModeError, LedgerLockedError: The ledger cannot be opened.
    """
    global _runtime, _atexit_registered
    if mode not in MODES:
        raise ConfigurationError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    if env not in ENVS:
        raise ConfigurationError(f"env must be one of {', '.join(ENVS)}, not {env!r}")
    for label, value in (("service", service), ("strategy", strategy)):
        if not value or not value.strip():
            raise ConfigurationError(f"{label} must not be empty")

    with _state_lock:
        if _runtime is not None:
            shutdown(emit=False)

        resolved = (config or LoggingConfig()).with_env(os.environ).resolved(env=env, mode=mode)
        run_id = context.mint_run_id()
        git_sha = _git_sha()
        identity = context.ProcessIdentity(
            service=service, strategy=strategy, env=env, mode=mode,
            version=version or (f"g{git_sha}" if git_sha else "unknown"), run_id=run_id)

        sinks: list[Sink] = []
        console = resolved.console
        out = stream if stream is not None else sys.stdout
        if console == "auto":
            console = "off" if mode == "test" else ("text" if _isatty(out) else "json")
        if console != "off":
            sinks.append(StreamSink(out, console))
        log_dir: str | None = None
        file_sink: FileSink | None = None
        if resolved.dir:
            log_dir = expand(resolved.dir, service=service, strategy=strategy, run_id=run_id)
            cleanup(log_dir, resolved.retention_days)
            file_sink = FileSink(log_dir, run_id, int(resolved.max_file_mb * 1024 * 1024))
            sinks.append(file_sink)
        sinks.extend(extra_sinks)

        try:
            ledger = LedgerRouter(
                mode=mode, service=service, strategy=strategy,
                shared_root=expand(resolved.ledger_dir, service=service, strategy=strategy,
                                   run_id=run_id) if resolved.ledger_dir else None,
                local_dir=log_dir)
            for symbol in symbols:
                ledger.open(symbol)
        except Exception:
            for sink in sinks:
                sink.close()
            raise

        context.set_identity(identity)
        runtime = Runtime(resolved, sinks, ledger,
                          synchronous=(mode == "test") if synchronous is None else synchronous)
        runtime.file_path = file_sink.path if file_sink else None

        root = logging.getLogger()
        for handler in list(root.handlers):
            if isinstance(handler, QuantHandler):
                root.removeHandler(handler)
        root.addHandler(runtime.handler)
        runtime.saved_levels["<root>"] = root.level
        root.setLevel(resolved.level or "INFO")
        for name, level in resolved.levels.items():
            target = logging.getLogger(name)
            runtime.saved_levels[name] = target.level
            target.setLevel(level)
        _runtime = runtime

        if install_hooks:
            hooks.install(handle_sigterm=handle_sigterm)
        if not _atexit_registered:
            atexit.register(shutdown)
            _atexit_registered = True

    event(_log, "system.run_started", "%s/%s started (%s, %s)", service, strategy, mode, env,
          config_sha256=_hashes(config_files), git_sha=git_sha,
          python=platform.python_version(), quantlog=__version__, argv=list(sys.argv),
          log_file=str(runtime.file_path) if runtime.file_path else None,
          ledger_target=_ledger_description(ledger))
    if mode in SHARED_MODES and resolved.ledger_dir is None:
        _log.warning("No [ledger].dir: the ledger rows of this %s run are not kept", mode)
    for path in ledger.repaired_paths():
        event(_log, "system.ledger_repaired", "Ledger %s ended in a torn line; terminated it",
              path, path=str(path))
    if env == "prod":
        _check_clock()
    return run_id


def event(logger: logging.Logger, name: str, msg: str = "", *args: Any,
          level: int | str | None = None, exc_info: Any = False, ledger: bool = False,
          symbol: str | None = None, setup_id: str | None = None,
          order_id: str | int | None = None, event_ts: Any = None, stacklevel: int = 1,
          **payload: Any) -> None:
    """
    Write one event, and its ledger row when ``ledger=True``.

    Args:
        logger: The module's logger (``get_logger(__name__)``).
        name: The event name, e.g. ``E.TRADE_OPENED``.
        msg: A short one-line rendering, with lazy ``%s`` arguments in ``args``.
        level: Overrides the event's default level.
        exc_info: Attach an exception (True: the one being handled).
        ledger: Also write the row to the trade ledger, synchronously.
        symbol, setup_id, order_id: Override the bound context.
        event_ts: Market time of the event; default: bound, then the clock,
            then the write time.
        stacklevel: As for ``logging.Logger.log``.
        **payload: The event's data.

    Raises:
        EventValidationError: The event breaks the taxonomy and validation is
            ``raise`` (``test`` and ``dev``). In prod it is written and tagged.
    """
    runtime = _runtime
    canonical, spec = resolve(name)
    if level is None:
        levelno = spec.level if spec is not None else logging.INFO
    else:
        levelno = level if isinstance(level, int) else logging.getLevelName(level.upper())
        if not isinstance(levelno, int):
            raise ValueError(f"unknown level {level!r}")
    log_it = logger.isEnabledFor(levelno)
    if not log_it and not ledger:
        return

    bound = context.current()
    symbol = symbol if symbol is not None else bound.get("symbol")
    setup_id = setup_id if setup_id is not None else bound.get("setup_id")
    order_id = order_id if order_id is not None else bound.get("order_id")
    market_time = event_ts if event_ts is not None else bound.get("event_ts")
    if market_time is None:
        market_time = _clock_now()

    digits = runtime.config.float_digits if runtime is not None else 10
    warnings: list[str] = []
    clean = sanitize(payload, float_digits=digits, warnings=warnings)
    issues = problems(canonical, spec, clean, symbol, setup_id, RESERVED_KEYS)
    domain = canonical.split(".", 1)[0]
    if ledger and domain not in LEDGER_DOMAINS:
        issues.append(f"{canonical}: the ledger takes only "
                      f"{', '.join(sorted(LEDGER_DOMAINS))} events")
    flags: dict[str, Any] = {}
    if issues:
        if runtime is not None and runtime.config.validation == "raise":
            raise EventValidationError("; ".join(issues))
        if runtime is not None:
            runtime.stats.add("invalid")
        if spec is None:
            flags["event_unknown"] = True
        flags["payload_invalid"] = issues
    if warnings:
        flags["payload_warnings"] = warnings

    if ledger and runtime is not None and domain in LEDGER_DOMAINS:
        _write_ledger(runtime, logger, canonical, domain, msg, args, clean, symbol,
                      setup_id, order_id, market_time)

    if log_it:
        details = {"event": canonical, "payload": clean, "symbol": symbol,
                   "setup_id": setup_id, "order_id": order_id, "event_ts": market_time,
                   "flags": flags}
        logger.log(levelno, msg, *args, exc_info=exc_info, extra={"ql": details},
                   stacklevel=stacklevel + 1)


def _write_ledger(runtime: Runtime, logger: logging.Logger, name: str, domain: str,
                  msg: str, args: tuple[Any, ...], payload: dict[str, Any],
                  symbol: str | None, setup_id: str | None, order_id: Any,
                  market_time: Any) -> None:
    identity = context.identity()
    now = iso_utc(time.time())
    try:
        message = msg % args if args else msg
    except (TypeError, ValueError):
        message = msg
    try:
        event_ts = to_iso(market_time) if market_time is not None else now
    except (TypeError, ValueError, OverflowError):
        event_ts = now
    row: dict[str, Any] = {
        "ts": now, "event_ts": event_ts, "schema": SCHEMA_VERSION,
        "service": identity.service, "strategy": identity.strategy, "env": identity.env,
        "mode": identity.mode, "host": identity.host, "pid": identity.pid,
        "version": identity.version, "run_id": identity.run_id, "event": name,
        "domain": domain,
    }
    if symbol:
        row["symbol"] = symbol
    if setup_id:
        row["setup_id"] = setup_id
    if order_id:
        row["order_id"] = str(order_id)
    row["msg"] = runtime.redactor.text(message.replace("\n", "\\n"))
    row["payload"] = runtime.redactor.payload(payload)
    try:
        if runtime.ledger.write(row) is not None:
            runtime.stats.add("ledger_rows")
    except LedgerError as exc:
        runtime.stats.add("ledger_failures")
        if runtime.config.validation == "raise":
            raise
        event(logger, "system.ledger_write_failed", "Ledger row %s for %s not written: %s",
              name, symbol, exc, exc_info=True, failed_event=name, failed_symbol=symbol)


def flush(timeout: float = 5.0) -> bool:
    """Wait until every queued record is written. Returns False on timeout."""
    runtime = _runtime
    return runtime.flush(timeout) if runtime is not None else True


def start_heartbeat(interval_s: float | None = None,
                    snapshot: Callable[[], dict[str, Any]] | None = None) -> Heartbeat:
    """
    Start the liveness heartbeat; ``shutdown()`` stops it.

    Args:
        interval_s: Seconds between beats (default ``heartbeat_interval_s``).
        snapshot: Returns the run's vital signs (open setups, feed ages,
            exchange clock offset), merged into each beat's payload.
    """
    runtime = _runtime
    if runtime is None:
        raise ConfigurationError("call configure() before start_heartbeat()")
    heartbeat = Heartbeat(interval_s or runtime.config.heartbeat_interval_s, snapshot)
    runtime.heartbeats.append(heartbeat)
    return heartbeat.start()


def stats() -> dict[str, Any]:
    """quantlog's own counters for this run (empty before ``configure()``)."""
    runtime = _runtime
    return runtime.snapshot() if runtime is not None else {}


def ledger_rows() -> list[dict[str, Any]]:
    """Ledger rows kept in memory (test mode, or a backtest with no log folder)."""
    runtime = _runtime
    return list(runtime.ledger.rows) if runtime is not None else []


def is_configured() -> bool:
    """True between ``configure()`` and ``shutdown()``."""
    return _runtime is not None


def log_file() -> Path | None:
    """The per-run log file of this run, if it has one."""
    runtime = _runtime
    return runtime.file_path if runtime is not None else None


def shutdown(timeout: float = 5.0, *, emit: bool = True) -> None:
    """
    Write ``system.run_stopped``, drain the queue and close every file.

    Safe to call more than once; also registered with ``atexit``.
    """
    global _runtime
    with _state_lock:
        runtime = _runtime
        if runtime is None:
            return
        for heartbeat in runtime.heartbeats:
            heartbeat.stop()
        if emit:
            runtime.flush(timeout)  # so the counters below include every queued record
            try:
                event(_log, "system.run_stopped", "Run stopped", **runtime.snapshot())
            except Exception:
                pass
        runtime.flush(timeout)
        root = logging.getLogger()
        root.removeHandler(runtime.handler)
        for name, level in runtime.saved_levels.items():
            (root if name == "<root>" else logging.getLogger(name)).setLevel(level)
        hooks.uninstall()
        _runtime = None
        runtime.close(timeout)
        context.reset()


def memory_sink() -> MemorySink:
    """A new in-memory sink, for ``configure(extra_sinks=[...])``."""
    return MemorySink()


# -- helpers ------------------------------------------------------------------

def _isatty(stream: IO[str]) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def _git_sha() -> str | None:
    if shutil.which("git") is None:
        return None
    try:
        result = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True,
                                text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def _hashes(paths: Iterable[str | Path]) -> dict[str, str] | None:
    result: dict[str, str] = {}
    for path in paths:
        try:
            result[str(path)] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError as exc:
            result[str(path)] = f"unreadable: {exc.strerror}"
    return result or None


def _ledger_description(ledger: LedgerRouter) -> str:
    if ledger.mode in SHARED_MODES:
        return str(ledger.shared_root) if ledger.shared_root else "not kept"
    if ledger.local_path is not None:
        return str(ledger.local_path)
    return "memory"


def _check_clock() -> None:
    if shutil.which("timedatectl") is None:
        return
    try:
        result = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return
    if result.stdout.strip() == "no":
        event(_log, "system.clock_unsynced",
              "The system clock is not NTP-synchronised; timestamps may drift",
              source="timedatectl")
