"""
The record envelope, version 1, and its JSON encoding.

Every log record and every ledger row is one JSON object on one line. The
fields and their order are fixed here; ``schema/envelope-v1.json`` is the same
contract as a JSON Schema, for other tools and for CI.

Values are made JSON-safe on the calling thread (``sanitize``), so a payload the
caller mutates afterwards cannot change a record already logged; the encoding
itself (``encode``) runs on the writer thread.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import math
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import PurePath
from typing import Any

SCHEMA_VERSION = 1

MODES = ("live", "paper", "backtest", "test")
ENVS = ("prod", "demo", "dev")
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

#: Field order of a log record. Optional fields are left out when empty.
RECORD_FIELDS = (
    "ts", "event_ts", "schema", "service", "strategy", "env", "mode", "host", "pid",
    "version", "run_id", "seq", "level", "logger", "event", "domain", "symbol",
    "setup_id", "order_id", "msg", "payload", "error",
)

#: Field order of a ledger row: the envelope without the log-only fields.
LEDGER_FIELDS = (
    "ts", "event_ts", "schema", "service", "strategy", "env", "mode", "host", "pid",
    "version", "run_id", "ledger_seq", "event", "domain", "symbol", "setup_id",
    "order_id", "msg", "payload",
)

#: Fields that are always present on a log record.
REQUIRED_RECORD_FIELDS = frozenset(RECORD_FIELDS) - {"symbol", "setup_id", "order_id", "error"}

#: Keys a payload may not use: they would shadow an envelope field.
RESERVED_KEYS = frozenset(RECORD_FIELDS) | {"ledger_seq"}

# Decimals travel through json.dumps as marked strings and are unquoted after,
# so their exact digits reach the file as a JSON number.
_DECIMAL_MARK = "\x00D"
_DECIMAL_RE = re.compile(r'"\\u0000D(-?[0-9]+(?:\.[0-9]+)?)"')


def iso_utc(moment: float | datetime) -> str:
    """
    Format an instant as ISO-8601 UTC with milliseconds.

    Args:
        moment: Epoch seconds, or a datetime (a naive one is taken as UTC).

    Returns:
        str: For example ``2026-12-14T09:36:12.481Z``.
    """
    if isinstance(moment, datetime):
        value = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        value = value.astimezone(UTC)
    else:
        value = datetime.fromtimestamp(moment, UTC)
    return f"{value:%Y-%m-%dT%H:%M:%S}.{value.microsecond // 1000:03d}Z"


def to_iso(value: Any) -> str:
    """
    Normalise a market-time value to ISO-8601 UTC with milliseconds.

    Accepts a datetime, a date, epoch seconds, epoch milliseconds (any number
    above 1e11, as exchanges send them) or an ISO string, which is returned as
    given.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, date):
        return f"{value.isoformat()}T00:00:00.000Z"
    if isinstance(value, (int, float, Decimal)):
        seconds = float(value)
        if abs(seconds) > 1e11:
            seconds /= 1000.0
        return iso_utc(seconds)
    raise TypeError(f"cannot read a timestamp from {type(value).__name__}")


def sanitize(value: Any, *, float_digits: int | None = 10,
             warnings: list[str] | None = None, path: str = "payload") -> Any:
    """
    Copy a value into JSON-safe types.

    Floats are rounded to ``float_digits`` significant digits (float noise such
    as ``108.99166666651145`` disappears); NaN and infinity become ``None`` and
    are listed in ``warnings``. Decimals are kept as they are: ``encode`` writes
    their exact digits.

    Args:
        value: The value to copy.
        float_digits: Significant digits kept on floats; None keeps them all.
        warnings: Collects the paths of values that could not be kept.
        path: The value's path, for the warnings.

    Returns:
        A copy made of dict, list, str, int, float, bool, None and Decimal.
    """
    if value is None or isinstance(value, (str, bool, int)) and not isinstance(value, enum.Enum):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            if warnings is not None:
                warnings.append(f"{path}: {value!r} written as null")
            return None
        return float(f"{value:.{float_digits}g}") if float_digits else value
    if isinstance(value, Decimal):
        if not value.is_finite():
            if warnings is not None:
                warnings.append(f"{path}: {value} written as null")
            return None
        return value
    if isinstance(value, dict):
        return {str(key): sanitize(item, float_digits=float_digits, warnings=warnings,
                                   path=f"{path}.{key}")
                for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
        return [sanitize(item, float_digits=float_digits, warnings=warnings,
                         path=f"{path}[{index}]")
                for index, item in enumerate(items)]
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return sanitize(value.value, float_digits=float_digits, warnings=warnings, path=path)
    if isinstance(value, PurePath):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return sanitize(dataclasses.asdict(value), float_digits=float_digits,
                        warnings=warnings, path=path)
    # numpy scalars and similar expose item(); anything else becomes its text.
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return sanitize(item(), float_digits=float_digits, warnings=warnings, path=path)
        except (TypeError, ValueError):
            pass
    return str(value)


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return _DECIMAL_MARK + format(value, "f")
    return str(value)


def encode(document: dict[str, Any]) -> str:
    """
    Encode one record as a single JSON line, without the trailing newline.

    Args:
        document: A record whose values went through ``sanitize``.

    Returns:
        str: The JSON text; Decimals appear as JSON numbers with exact digits.
    """
    text = json.dumps(document, ensure_ascii=False, default=_default, allow_nan=False,
                      separators=(",", ":"))
    if _DECIMAL_MARK[0] in text or "\\u0000D" in text:
        text = _DECIMAL_RE.sub(r"\1", text)
    return text


def ordered(document: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """Return the document with its fields in envelope order, extras last."""
    result = {name: document[name] for name in fields if name in document}
    for name, value in document.items():
        if name not in result:
            result[name] = value
    return result
