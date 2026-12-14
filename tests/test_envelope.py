from __future__ import annotations

import enum
import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from quantlog.envelope import RECORD_FIELDS, encode, iso_utc, ordered, sanitize, to_iso


def test_iso_utc_has_milliseconds_and_z() -> None:
    assert iso_utc(0) == "1970-01-01T00:00:00.000Z"
    assert iso_utc(1735894800.1234) == "2025-01-03T09:00:00.123Z"


def test_iso_utc_converts_aware_and_assumes_utc_for_naive() -> None:
    madrid = timezone(timedelta(hours=1))
    assert iso_utc(datetime(2026, 1, 1, 10, 0, tzinfo=madrid)) == "2026-01-01T09:00:00.000Z"
    assert iso_utc(datetime(2026, 1, 1, 10, 0)) == "2026-01-01T10:00:00.000Z"


@pytest.mark.parametrize("value, expected", [
    (1735894800, "2025-01-03T09:00:00.000Z"),           # epoch seconds
    (1735894800000, "2025-01-03T09:00:00.000Z"),        # epoch milliseconds (exchanges)
    (Decimal("1735894800.5"), "2025-01-03T09:00:00.500Z"),
    (datetime(2025, 1, 3, 9, tzinfo=UTC), "2025-01-03T09:00:00.000Z"),
    (date(2025, 1, 3), "2025-01-03T00:00:00.000Z"),
    ("2025-01-03T09:00:00.000Z", "2025-01-03T09:00:00.000Z"),
])
def test_to_iso_reads_every_market_time_form(value: object, expected: str) -> None:
    assert to_iso(value) == expected


def test_to_iso_rejects_other_types() -> None:
    with pytest.raises(TypeError):
        to_iso(object())


def test_sanitize_rounds_float_noise() -> None:
    assert sanitize(108.99166666651145) == 108.9916667
    assert sanitize(108.99166666651145, float_digits=None) == 108.99166666651145


def test_sanitize_turns_nan_and_infinity_into_null_with_warnings() -> None:
    warnings: list[str] = []
    result = sanitize({"a": math.nan, "b": [math.inf], "c": Decimal("NaN")}, warnings=warnings)
    assert result == {"a": None, "b": [None], "c": None}
    assert warnings == ["payload.a: nan written as null", "payload.b[0]: inf written as null",
                        "payload.c: NaN written as null"]


def test_sanitize_copies_containers_and_converts_known_types() -> None:
    class Side(enum.Enum):
        LONG = "LONG"

    @dataclass
    class Leg:
        price: Decimal
        qty: int

    source = {"legs": [Leg(Decimal("1.5"), 2)], "tags": {"b", "a"}, "pair": (1, 2),
              "side": Side.LONG, "path": Path("/tmp/x"), 3: "int key",
              "when": datetime(2025, 1, 3, 9, tzinfo=UTC), "day": date(2025, 1, 3)}
    result = sanitize(source)
    assert result == {"legs": [{"price": Decimal("1.5"), "qty": 2}], "tags": ["a", "b"],
                      "pair": [1, 2], "side": "LONG", "path": "/tmp/x", "3": "int key",
                      "when": "2025-01-03T09:00:00.000Z", "day": "2025-01-03"}
    source["pair"] = None
    assert result["pair"] == [1, 2]  # a copy: later changes don't leak into the record


def test_sanitize_uses_item_for_numpy_like_scalars_and_str_otherwise() -> None:
    class Scalar:
        def item(self) -> float:
            return 1.25

    class Other:
        def __str__(self) -> str:
            return "other"

    assert sanitize(Scalar()) == 1.25
    assert sanitize(Other()) == "other"


def test_encode_writes_decimals_as_exact_json_numbers() -> None:
    text = encode({"price": Decimal("211.5093"), "neg": Decimal("-0.00012345678901234567"),
                   "big": Decimal("1E+3"), "note": "211.5093", "list": [Decimal("1.10")]})
    assert text == ('{"price":211.5093,"neg":-0.00012345678901234567,"big":1000,'
                    '"note":"211.5093","list":[1.10]}')
    assert json.loads(text, parse_float=Decimal)["neg"] == Decimal("-0.00012345678901234567")


def test_encode_is_one_line_and_keeps_unicode() -> None:
    text = encode({"msg": "línea\ncon salto", "arrow": "→"})
    assert "\n" not in text
    assert "→" in text and "línea" in text


def test_ordered_puts_envelope_fields_first_and_extras_last() -> None:
    document = {"payload": {}, "zzz": 1, "ts": "t", "event": "e"}
    assert list(ordered(document, RECORD_FIELDS)) == ["ts", "event", "payload", "zzz"]
