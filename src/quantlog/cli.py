"""
The ``quantlog`` command.

::

    quantlog validate FILE...           check files against envelope v1, report seq gaps
    quantlog tail [-f] FILE             print records as text lines
    quantlog ledger rebuild PATH...     setups, daily P&L and ledger_seq gaps
    quantlog convert IN OUT ...         rewrite pre-v1 trend-following/FTS JSONL as v1
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import IO, Any

from .envelope import ENVS, LEDGER_FIELDS, MODES, RECORD_FIELDS, SCHEMA_VERSION, encode, ordered
from .events.registry import PLAIN_EVENT, resolve
from .formatters import text_line
from .ledger import reader
from .runtime import __version__
from .validate import validate_files


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def _open(path: Path, mode: str = "rt") -> IO[Any]:
    if path.suffix == ".gz":
        return gzip.open(path, mode, encoding="utf-8")  # type: ignore[return-value]
    return open(path, mode, encoding="utf-8")


# -- validate -------------------------------------------------------------------

def _validate(args: argparse.Namespace) -> int:
    report = validate_files(args.files, allow_unknown=args.allow_unknown)
    for problem in report.problems:
        _out(problem)
    for gap in report.gaps:
        _out(f"gap: {gap}")
    status = "ok" if report.ok and not report.gaps else "FAILED"
    _out(f"{report.lines} lines, {len(report.problems)} problems, "
         f"{len(report.gaps)} gaps: {status}")
    return 0 if report.ok and (args.allow_gaps or not report.gaps) else 1


# -- tail -------------------------------------------------------------------------

def _follow(handle: IO[str]) -> Iterator[str]:
    while True:
        line = handle.readline()
        if line:
            yield line
        else:
            time.sleep(0.25)


def _tail(args: argparse.Namespace) -> int:
    path = Path(args.file)
    with _open(path) as handle:
        lines: Iterator[str] = _follow(handle) if args.follow else iter(handle)
        try:
            for line in lines:
                if not line.strip():
                    continue
                try:
                    document = json.loads(line, parse_float=Decimal)
                except ValueError:
                    _out(line.rstrip("\n"))
                    continue
                if args.event and document.get("event") != args.event:
                    continue
                _out(text_line(document))
        except KeyboardInterrupt:
            return 0
    return 0


# -- ledger ---------------------------------------------------------------------

def _ledger_rebuild(args: argparse.Namespace) -> int:
    errors: list[str] = []
    setups = reader.rebuild(args.paths, errors=errors)
    if args.json:
        _out(json.dumps([{
            "setup_id": s.setup_id, "symbol": s.symbol, "service": s.service,
            "strategy": s.strategy, "mode": s.mode, "side": s.side, "opened_at": s.opened_at,
            "closed_at": s.closed_at, "close_reason": s.close_reason,
            "realized_pnl_usdt": s.realized_pnl_usdt, "fees_usdt": s.fees_usdt,
            "rows": len(s.rows)} for s in setups], default=str, indent=2))
    else:
        _out(f"{'setup':<40} {'side':<5} {'opened':<24} {'closed':<24} "
             f"{'reason':<12} {'pnl_usdt':>12} {'fees_usdt':>10}")
        for s in setups:
            _out(f"{s.setup_id:<40} {s.side or '-':<5} {s.opened_at or '-':<24} "
                 f"{s.closed_at or 'open':<24} {s.close_reason or '-':<12} "
                 f"{str(s.realized_pnl_usdt) if s.realized_pnl_usdt is not None else '-':>12} "
                 f"{str(s.fees_usdt) if s.fees_usdt is not None else '-':>10}")
        _out()
        _out("Realized P&L by UTC day (compare with BingX fund flow):")
        for day, total in reader.daily_pnl(setups).items():
            _out(f"  {day}  {total}")
    gaps = 0
    for path in reader.files(args.paths):
        for first, last in reader.seq_gaps(path):
            gaps += 1
            _out(f"gap: {path}: ledger_seq {first}..{last} missing")
    for error in errors:
        _out(f"unreadable: {error}")
    return 1 if gaps or errors else 0


# -- convert --------------------------------------------------------------------

_EXC_TYPE = re.compile(r"^([A-Za-z_][\w.]*)(?::|$)")


def _convert_document(old: dict[str, Any], args: argparse.Namespace,
                      ledger_seq: dict[str, int]) -> dict[str, Any]:
    is_ledger = "level" not in old
    name, _ = resolve(old.get("event") or PLAIN_EVENT)
    if name == "":
        name = PLAIN_EVENT
    document: dict[str, Any] = {
        "ts": old.get("ts"), "event_ts": old.get("ts"), "schema": SCHEMA_VERSION,
        "service": args.service, "strategy": args.strategy, "env": args.env,
        "mode": args.mode, "host": args.host, "pid": 0, "version": args.version,
        "run_id": old.get("run_id") or "-",
        "event": name, "domain": name.split(".", 1)[0] if "." in name else PLAIN_EVENT,
    }
    if is_ledger:
        # Pre-v1 ledgers restarted seq in every process; v1 numbers the file once.
        ledger_seq["file"] = ledger_seq.get("file", 0) + 1
        document["ledger_seq"] = ledger_seq["file"]
    else:
        document["seq"] = old.get("seq") or 1
        document["level"] = old.get("level", "INFO")
        document["logger"] = old.get("logger", "")
    for field_name in ("symbol", "setup_id"):
        if old.get(field_name):
            document[field_name] = old[field_name]
    document["msg"] = str(old.get("msg", "")).replace("\n", "\\n")
    document["payload"] = old.get("payload") if isinstance(old.get("payload"), dict) else {}
    if old.get("exc") and not is_ledger:
        stack = str(old["exc"])
        last = stack.strip().splitlines()[-1] if stack.strip() else ""
        match = _EXC_TYPE.match(last)
        document["error"] = {"type": match.group(1) if match else "Exception",
                             "message": last.split(":", 1)[1].strip() if ":" in last else "",
                             "stack": stack}
    return ordered(document, LEDGER_FIELDS if is_ledger else RECORD_FIELDS)


def _convert(args: argparse.Namespace) -> int:
    source, target = Path(args.input), Path(args.output)
    ledger_seq: dict[str, int] = {}
    converted = skipped = 0
    with _open(source) as handle, open(target, "w", encoding="utf-8") as out:
        for line in handle:
            if not line.strip():
                continue
            try:
                old = json.loads(line, parse_float=Decimal)
            except ValueError:
                skipped += 1
                continue
            if not isinstance(old, dict):
                skipped += 1
                continue
            out.write(encode(_convert_document(old, args, ledger_seq)) + "\n")
            converted += 1
    _out(f"{converted} records converted, {skipped} lines skipped -> {target}")
    return 0


# -- entry point --------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quantlog", description=__doc__.split("::")[0].strip(),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"quantlog {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="check files against envelope v1")
    validate.add_argument("files", nargs="+")
    validate.add_argument("--allow-unknown", action="store_true",
                          help="accept event names registered by other projects")
    validate.add_argument("--allow-gaps", action="store_true",
                          help="report seq gaps without failing")
    validate.set_defaults(handler=_validate)

    tail = commands.add_parser("tail", help="print records as text lines")
    tail.add_argument("file")
    tail.add_argument("-f", "--follow", action="store_true", help="keep reading new lines")
    tail.add_argument("--event", help="only this event name")
    tail.set_defaults(handler=_tail)

    ledger = commands.add_parser("ledger", help="ledger tools")
    ledger_commands = ledger.add_subparsers(dest="ledger_command", required=True)
    rebuild = ledger_commands.add_parser("rebuild", help="setups, daily P&L and gaps")
    rebuild.add_argument("paths", nargs="+")
    rebuild.add_argument("--json", action="store_true")
    rebuild.set_defaults(handler=_ledger_rebuild)

    convert = commands.add_parser("convert", help="rewrite pre-v1 JSONL as envelope v1")
    convert.add_argument("input")
    convert.add_argument("output")
    convert.add_argument("--service", required=True)
    convert.add_argument("--strategy", required=True)
    convert.add_argument("--env", required=True, choices=ENVS)
    convert.add_argument("--mode", required=True, choices=MODES)
    convert.add_argument("--host", default="unknown")
    convert.add_argument("--version", dest="version", default="pre-v1")
    convert.set_defaults(handler=_convert)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
