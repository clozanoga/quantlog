"""
Checking files against envelope v1, without third-party packages.

The checks match ``schema/envelope-v1.json`` and ``schema/ledger-v1.json``
(a test keeps them in step) and add what a schema cannot see: unknown event
names and ``seq`` gaps within a run.
"""

from __future__ import annotations

import gzip
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .envelope import ENVS, LEVELS, MODES, SCHEMA_VERSION
from .events.core import DOMAINS, LEDGER_DOMAINS
from .events.registry import PLAIN_EVENT, known_names

INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
EVENT_NAME = re.compile(r"^[a-z]+\.[a-z][a-z0-9_]*$")

_COMMON = ("ts", "event_ts", "schema", "service", "strategy", "env", "mode", "host", "pid",
           "version", "run_id", "event", "domain", "msg", "payload")
RECORD_REQUIRED = _COMMON + ("seq", "level", "logger")
LEDGER_REQUIRED = _COMMON + ("ledger_seq", "symbol")
RECORD_ALLOWED = frozenset(RECORD_REQUIRED) | {
    "symbol", "setup_id", "order_id", "error", "event_unknown", "payload_invalid",
    "payload_warnings"}
LEDGER_ALLOWED = frozenset(LEDGER_REQUIRED) | {"setup_id", "order_id"}


def is_ledger_row(document: dict[str, Any]) -> bool:
    """Ledger rows carry ``ledger_seq``; log records carry ``seq``."""
    return "ledger_seq" in document


def check(document: Any, *, allow_unknown: bool = False) -> list[str]:
    """
    List every way a record or ledger row breaks envelope v1.

    Args:
        document: One parsed line.
        allow_unknown: Accept event names this installation does not know
            (another project's registered events).
    """
    if not isinstance(document, dict):
        return ["not a JSON object"]
    ledger = is_ledger_row(document)
    required = LEDGER_REQUIRED if ledger else RECORD_REQUIRED
    allowed = LEDGER_ALLOWED if ledger else RECORD_ALLOWED
    found = [f"missing {name}" for name in required if name not in document]
    found += [f"unexpected field {name}" for name in sorted(set(document) - allowed)]

    for name in ("ts", "event_ts"):
        value = document.get(name)
        if value is not None and not (isinstance(value, str) and INSTANT.match(value)):
            found.append(f"{name} is not ISO-8601 UTC with milliseconds: {value!r}")
    if "schema" in document and document["schema"] != SCHEMA_VERSION:
        found.append(f"schema is {document['schema']!r}, expected {SCHEMA_VERSION}")
    for name in ("service", "strategy", "run_id"):
        value = document.get(name)
        if name in document and not (isinstance(value, str) and value):
            found.append(f"{name} must be a non-empty string")
    for name in ("host", "version", "logger"):
        if name in document and not isinstance(document[name], str):
            found.append(f"{name} must be a string")
    if "env" in document and document["env"] not in ENVS:
        found.append(f"env {document['env']!r} is not one of {', '.join(ENVS)}")
    if "mode" in document and document["mode"] not in MODES:
        found.append(f"mode {document['mode']!r} is not one of {', '.join(MODES)}")
    for name, minimum in (("pid", 0), ("seq", 1), ("ledger_seq", 1)):
        if name in document:
            value = document[name]
            if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
                found.append(f"{name} must be an integer of at least {minimum}")
    if "level" in document and document["level"] not in LEVELS:
        found.append(f"level {document['level']!r} is not one of {', '.join(LEVELS)}")

    event = document.get("event")
    if "event" in document:
        if not isinstance(event, str) or not (
                EVENT_NAME.match(event) or (event == PLAIN_EVENT and not ledger)):
            found.append(f"event {event!r} is not a 'domain.verb_noun' name")
        elif not allow_unknown and event != PLAIN_EVENT and event not in known_names():
            found.append(f"unknown event {event!r}")
    domains = LEDGER_DOMAINS if ledger else frozenset(DOMAINS) | {PLAIN_EVENT}
    domain = document.get("domain")
    if "domain" in document:
        if domain not in domains:
            found.append(f"domain {domain!r} is not one of {', '.join(sorted(domains))}")
        elif isinstance(event, str) and event.split(".", 1)[0] != domain:
            found.append(f"domain {domain!r} does not match event {event!r}")
    for name in ("symbol", "setup_id", "order_id"):
        if name in document and not (isinstance(document[name], str) and document[name]):
            found.append(f"{name} must be a non-empty string")
    if "msg" in document and (not isinstance(document["msg"], str) or "\n" in document["msg"]):
        found.append("msg must be a one-line string")
    if "payload" in document and not isinstance(document["payload"], dict):
        found.append("payload must be an object")
    error = document.get("error")
    if "error" in document and not (isinstance(error, dict) and all(
            isinstance(error.get(key), str) for key in ("type", "message", "stack"))):
        found.append("error must have string type, message and stack")
    return found


@dataclass
class Report:
    """The result of validating one or more files."""

    lines: int = 0
    problems: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def validate_files(paths: list[str | Path], *, allow_unknown: bool = False,
                   max_problems: int = 200) -> Report:
    """
    Validate JSONL files (plain or gzip) and look for ``seq`` gaps per run.

    A gap is reported only when no ``system.records_dropped`` record of the
    same run accounts for it.
    """
    report = Report()
    seqs: dict[tuple[str, str], list[int]] = defaultdict(list)
    dropped: dict[str, int] = defaultdict(int)
    for path in map(Path, paths):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                report.lines += 1
                try:
                    document = json.loads(line, parse_float=Decimal)
                except ValueError as exc:
                    issues = [f"not JSON: {exc}"]
                    document = None
                else:
                    issues = check(document, allow_unknown=allow_unknown)
                for issue in issues:
                    if len(report.problems) < max_problems:
                        report.problems.append(f"{path}:{number}: {issue}")
                if isinstance(document, dict) and isinstance(document.get("run_id"), str):
                    if is_ledger_row(document):
                        key = (str(path), "ledger")
                        value = document.get("ledger_seq")
                    else:
                        key = (document["run_id"], "seq")
                        value = document.get("seq")
                    if isinstance(value, int):
                        seqs[key].append(value)
                    if document.get("event") == "system.records_dropped":
                        count = (document.get("payload") or {}).get("count")
                        if isinstance(count, int):
                            dropped[document["run_id"]] += count
    for (owner, kind), values in sorted(seqs.items()):
        values.sort()
        missing = 0
        for previous, current in zip(values, values[1:], strict=False):
            if current > previous + 1:
                missing += current - previous - 1
        if kind == "seq" and missing > dropped.get(owner, 0):
            report.gaps.append(
                f"run {owner}: {missing} records missing from seq, "
                f"{dropped.get(owner, 0)} reported dropped")
        elif kind == "ledger" and missing:
            report.gaps.append(f"ledger {owner}: {missing} rows missing from ledger_seq")
    return report
