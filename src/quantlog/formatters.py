"""Human rendering of a record: one greppable line for terminals and ``quantlog tail``."""

from __future__ import annotations

from typing import Any

from .envelope import encode


def text_line(document: dict[str, Any]) -> str:
    """
    Render a record as one line, plus its traceback when it has one.

    Format: ``ts LEVEL [logger] symbol event — msg {payload}``.
    """
    parts = [str(document.get("ts", "")), f"{document.get('level', ''):<7}",
             f"[{document.get('logger', '')}]"]
    symbol = document.get("symbol")
    if symbol:
        parts.append(str(symbol))
    event = document.get("event") or ""
    if event and event != "log":
        parts.append(event)
    message = document.get("msg") or ""
    if message and message != event:
        parts.append(f"— {message}")
    payload = document.get("payload")
    if payload:
        parts.append(encode(payload))
    line = " ".join(parts)
    error = document.get("error")
    if error and error.get("stack"):
        line += "\n" + str(error["stack"]).rstrip()
    return line
