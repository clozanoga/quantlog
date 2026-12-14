"""
Reading the ledger back: rows, setups, P&L and sequence gaps.

Numbers are parsed as ``Decimal``, so totals match the exchange to the last
digit. A setup's totals are the ones its ``trade.closed`` row carries
(``realized_pnl_usdt`` and ``fees_usdt`` for the whole setup).
"""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any


@dataclass
class Setup:
    """One setup, rebuilt from its ledger rows."""

    setup_id: str
    symbol: str | None = None
    service: str | None = None
    strategy: str | None = None
    mode: str | None = None
    side: str | None = None
    opened_at: str | None = None
    closed_at: str | None = None
    close_reason: str | None = None
    realized_pnl_usdt: Decimal | None = None
    fees_usdt: Decimal | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None


def files(paths: Iterable[str | Path]) -> list[Path]:
    """Expand files and folders into ledger files (``*.jsonl``, ``*.jsonl.gz``), sorted."""
    found: list[Path] = []
    for item in paths:
        path = Path(item)
        if path.is_dir():
            found.extend(sorted(path.rglob("*.jsonl")) + sorted(path.rglob("*.jsonl.gz")))
        else:
            found.append(path)
    return found


def iter_rows(paths: Iterable[str | Path], errors: list[str] | None = None
              ) -> Iterator[dict[str, Any]]:
    """
    Yield every row of the given files and folders.

    Args:
        paths: Ledger files or folders.
        errors: Collects ``path:line: problem`` for lines that do not parse;
            when None, such lines are skipped silently.
    """
    for path in files(paths):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line, parse_float=Decimal)
                except ValueError as exc:
                    if errors is not None:
                        errors.append(f"{path}:{number}: {exc}")
                    continue
                if isinstance(row, dict):
                    yield row
                elif errors is not None:
                    errors.append(f"{path}:{number}: not a JSON object")


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def rebuild(paths: Iterable[str | Path] | None = None, *,
            rows: Iterable[dict[str, Any]] | None = None,
            errors: list[str] | None = None) -> list[Setup]:
    """
    Rebuild every setup from ledger rows.

    Args:
        paths: Ledger files or folders to read.
        rows: Rows already in memory (instead of, or as well as, ``paths``).
        errors: Collects unparseable lines.

    Returns:
        The setups, ordered by when they were opened.
    """
    every: list[dict[str, Any]] = list(rows or [])
    if paths is not None:
        every.extend(iter_rows(paths, errors))
    every.sort(key=lambda row: (str(row.get("event_ts", "")), row.get("ledger_seq", 0)))

    setups: dict[str, Setup] = {}
    for row in every:
        setup_id = row.get("setup_id")
        if not setup_id:
            continue
        setup = setups.get(setup_id)
        if setup is None:
            setup = setups[setup_id] = Setup(
                setup_id=setup_id, symbol=row.get("symbol"), service=row.get("service"),
                strategy=row.get("strategy"), mode=row.get("mode"))
        setup.rows.append(row)
        payload = row.get("payload") or {}
        name = row.get("event")
        if name == "trade.opened":
            setup.side = payload.get("side", setup.side)
            setup.opened_at = setup.opened_at or row.get("event_ts")
        elif name == "trade.closed":
            setup.side = setup.side or payload.get("side")
            setup.closed_at = row.get("event_ts")
            setup.close_reason = payload.get("reason")
            setup.realized_pnl_usdt = _decimal(payload.get("realized_pnl_usdt"))
            setup.fees_usdt = _decimal(payload.get("fees_usdt"))
        if setup.opened_at is None:
            setup.opened_at = row.get("event_ts")
    return sorted(setups.values(), key=lambda setup: str(setup.opened_at))


def daily_pnl(setups: Iterable[Setup]) -> dict[str, Decimal]:
    """
    Realized P&L per UTC day of closing, for comparison with BingX fund flow.

    Returns:
        ``{"2026-12-14": Decimal("12.34"), ...}``, days in order.
    """
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for setup in setups:
        if setup.closed_at and setup.realized_pnl_usdt is not None:
            totals[setup.closed_at[:10]] += setup.realized_pnl_usdt
    return dict(sorted(totals.items()))


def seq_gaps(path: str | Path) -> list[tuple[int, int]]:
    """
    Missing ``ledger_seq`` ranges of one ledger file.

    Returns:
        ``[(first_missing, last_missing), ...]``; empty when the file is whole.
    """
    gaps: list[tuple[int, int]] = []
    previous = 0
    for row in iter_rows([path]):
        seq = row.get("ledger_seq")
        if not isinstance(seq, int):
            continue
        if seq > previous + 1:
            gaps.append((previous + 1, seq - 1))
        previous = max(previous, seq)
    return gaps
