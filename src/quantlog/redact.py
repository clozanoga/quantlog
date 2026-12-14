"""
Secret masking, applied to every record and ledger row before it is queued.

Payload values whose key is a secret's name are replaced, at any depth, and
``key=value`` or ``"key": "value"`` text inside messages and tracebacks (a
signed URL, a header dict) has its value replaced too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

MASK = "***"


class Redactor:
    """Masks the values of the given secret names."""

    def __init__(self, keys: Iterable[str]):
        self.keys = frozenset(key.lower() for key in keys)
        names = sorted(self.keys, key=len, reverse=True)
        self._text = re.compile(
            r"(?i)(?<![A-Za-z0-9])(" + "|".join(re.escape(name) for name in names) + r")"
            r"([\"']?\s*[:=]\s*[\"']?)([^\"'&\s,;}]+)"
        ) if names else None

    def payload(self, value: Any) -> Any:
        """Return a copy of ``value`` with secret keys masked at every depth."""
        if isinstance(value, dict):
            return {key: MASK if str(key).lower() in self.keys else self.payload(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [self.payload(item) for item in value]
        if isinstance(value, str):
            return self.text(value)
        return value

    def text(self, value: str) -> str:
        """Return ``value`` with every ``secret=value`` pair masked."""
        if self._text is None or not value:
            return value
        return self._text.sub(lambda match: match.group(1) + match.group(2) + MASK, value)
