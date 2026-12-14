"""
Logging settings: a ``[logging]`` and a ``[ledger]`` table in the project's
TOML, each key overridable by a ``QUANTLOG_*`` environment variable.

Settings left unset take the default of the run's ``env`` and ``mode``
(``LoggingConfig.resolved``):

=================  ==============  ==============  ===============
setting            prod            demo / dev      mode = test
=================  ==============  ==============  ===============
level              INFO            DEBUG           DEBUG
console (auto)     json            text on a tty   off
validation         tag and count   raise           raise
=================  ==============  ==============  ===============
"""

from __future__ import annotations

import dataclasses
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .envelope import LEVELS
from .errors import ConfigurationError

CONSOLE_MODES = ("auto", "text", "json", "off")
VALIDATION_MODES = ("raise", "tag")

DEFAULT_REDACT_KEYS = (
    "api_key", "apikey", "secret", "secret_key", "signature", "token", "listenkey",
    "chat_id", "password", "passphrase",
)

#: Library loggers kept at WARNING unless the project says otherwise.
DEFAULT_LIBRARY_LEVELS = {
    "asyncio": "WARNING", "ccxt": "WARNING", "matplotlib": "WARNING", "PIL": "WARNING",
    "requests": "WARNING", "urllib3": "WARNING", "websocket": "WARNING",
    "websockets": "WARNING",
}

_ENV_KEYS: dict[str, str] = {
    "level": "QUANTLOG_LEVEL",
    "console": "QUANTLOG_CONSOLE",
    "dir": "QUANTLOG_DIR",
    "max_file_mb": "QUANTLOG_MAX_FILE_MB",
    "retention_days": "QUANTLOG_RETENTION_DAYS",
    "heartbeat_interval_s": "QUANTLOG_HEARTBEAT_INTERVAL_S",
    "queue_size": "QUANTLOG_QUEUE_SIZE",
    "float_digits": "QUANTLOG_FLOAT_DIGITS",
    "validation": "QUANTLOG_VALIDATION",
    "ledger_dir": "QUANTLOG_LEDGER_DIR",
}

_LOGGING_KEYS = frozenset(_ENV_KEYS) - {"ledger_dir"} | {"levels", "redact"}


@dataclass(frozen=True)
class LoggingConfig:
    """
    How a process logs.

    Attributes:
        level: Lowest level written (None: by env and mode).
        console: ``auto`` (text on a terminal, JSON otherwise), ``text``,
            ``json`` or ``off``.
        dir: Folder of the per-run JSONL file (None: no file). May use
            ``{service}``, ``{strategy}`` and ``{run_id}``.
        max_file_mb: Size at which the per-run file rolls over to a gzip part.
        retention_days: Age after which old files in ``dir`` are deleted at startup.
        heartbeat_interval_s: Default interval of ``start_heartbeat()``.
        queue_size: Records the queue holds before it starts dropping.
        float_digits: Significant digits kept on floats (None: all).
        levels: Levels per logger name, added to the library defaults.
        redact_keys: Payload keys whose values are masked (case-insensitive).
        ledger_dir: Root of the live and paper ledgers (None: no shared ledger).
        validation: ``raise`` or ``tag`` (None: by env and mode).
    """

    level: str | None = None
    console: str = "auto"
    dir: str | None = None
    max_file_mb: float = 200
    retention_days: float = 14
    heartbeat_interval_s: float = 60
    queue_size: int = 10_000
    float_digits: int | None = 10
    levels: Mapping[str, str] = field(default_factory=dict)
    redact_keys: tuple[str, ...] = DEFAULT_REDACT_KEYS
    ledger_dir: str | None = None
    validation: str | None = None

    # -- loading ------------------------------------------------------------

    @classmethod
    def from_toml(cls, path: str | Path, *, environ: Mapping[str, str] | None = None
                  ) -> LoggingConfig:
        """
        Read the ``[logging]`` and ``[ledger]`` tables of a TOML file.

        Environment variables (``QUANTLOG_*``) override the file.

        Raises:
            ConfigurationError: The file has an unknown key or a bad value.
        """
        try:
            with open(path, "rb") as handle:
                document = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigurationError(f"cannot read {path}: {exc}") from exc
        config = cls.from_mapping(document.get("logging", {}), document.get("ledger", {}))
        return config.with_env(os.environ if environ is None else environ)

    @classmethod
    def from_mapping(cls, logging_table: Mapping[str, Any],
                     ledger_table: Mapping[str, Any] | None = None) -> LoggingConfig:
        """Build a config from the two TOML tables, already parsed."""
        unknown = set(logging_table) - _LOGGING_KEYS
        if unknown:
            raise ConfigurationError(f"unknown [logging] keys: {', '.join(sorted(unknown))}")
        values: dict[str, Any] = {key: value for key, value in logging_table.items()
                                  if key not in ("levels", "redact")}
        if "levels" in logging_table:
            values["levels"] = dict(logging_table["levels"])
        redact = logging_table.get("redact", {})
        if redact:
            unknown = set(redact) - {"keys"}
            if unknown:
                raise ConfigurationError(
                    f"unknown [logging.redact] keys: {', '.join(sorted(unknown))}")
            values["redact_keys"] = tuple(redact.get("keys", DEFAULT_REDACT_KEYS))
        ledger_table = ledger_table or {}
        unknown = set(ledger_table) - {"dir"}
        if unknown:
            raise ConfigurationError(f"unknown [ledger] keys: {', '.join(sorted(unknown))}")
        if "dir" in ledger_table:
            values["ledger_dir"] = ledger_table["dir"]
        if values.get("dir") == "":
            values["dir"] = None
        config = cls(**values)
        config.check()
        return config

    def with_env(self, environ: Mapping[str, str]) -> LoggingConfig:
        """Return a copy with every ``QUANTLOG_*`` variable applied."""
        changes: dict[str, Any] = {}
        for name, variable in _ENV_KEYS.items():
            raw = environ.get(variable)
            if raw is None:
                continue
            current = getattr(self, name)
            if name in ("dir", "ledger_dir"):
                changes[name] = raw or None
            elif name == "queue_size":
                changes[name] = _number(variable, raw, int)
            elif name == "float_digits":
                changes[name] = None if raw.lower() in ("", "none") else _number(
                    variable, raw, int)
            elif isinstance(current, (int, float)) and not isinstance(current, bool):
                changes[name] = _number(variable, raw, float)
            else:
                changes[name] = raw
        if not changes:
            return self
        config = dataclasses.replace(self, **changes)
        config.check()
        return config

    # -- resolution -----------------------------------------------------------

    def resolved(self, *, env: str, mode: str) -> LoggingConfig:
        """
        Return a copy with every unset setting filled in for this env and mode.

        Raises:
            ConfigurationError: A path is relative in prod, or a value is bad.
        """
        strict = mode == "test" or env == "dev"
        levels = dict(DEFAULT_LIBRARY_LEVELS)
        levels.update(self.levels)
        config = dataclasses.replace(
            self,
            level=(self.level or ("INFO" if env == "prod" else "DEBUG")).upper(),
            validation=self.validation or ("raise" if strict else "tag"),
            levels={name: value.upper() for name, value in levels.items()},
            redact_keys=tuple(key.lower() for key in self.redact_keys),
        )
        config.check()
        if env == "prod":
            for name in ("dir", "ledger_dir"):
                value = getattr(config, name)
                if value is not None and not Path(value).is_absolute():
                    raise ConfigurationError(
                        f"{name} must be an absolute path in prod, not {value!r}")
        return config

    def check(self) -> None:
        """
        Check every value.

        Raises:
            ConfigurationError: The first bad value found.
        """
        if self.level is not None and self.level.upper() not in LEVELS:
            raise ConfigurationError(f"level must be one of {', '.join(LEVELS)}")
        if self.console not in CONSOLE_MODES:
            raise ConfigurationError(f"console must be one of {', '.join(CONSOLE_MODES)}")
        if self.validation is not None and self.validation not in VALIDATION_MODES:
            raise ConfigurationError(
                f"validation must be one of {', '.join(VALIDATION_MODES)}")
        for name in ("max_file_mb", "retention_days", "heartbeat_interval_s"):
            if getattr(self, name) <= 0:
                raise ConfigurationError(f"{name} must be positive")
        if self.queue_size < 1:
            raise ConfigurationError("queue_size must be at least 1")
        if self.float_digits is not None and not 1 <= self.float_digits <= 17:
            raise ConfigurationError("float_digits must be between 1 and 17")
        for name, value in self.levels.items():
            if str(value).upper() not in LEVELS:
                raise ConfigurationError(f"levels.{name} must be one of {', '.join(LEVELS)}")


def expand(path: str, **fields: str) -> str:
    """Replace ``{service}``, ``{strategy}`` and ``{run_id}`` in a path."""
    for name, value in fields.items():
        path = path.replace("{" + name + "}", value)
    return path


def _number(variable: str, raw: str, kind: type) -> Any:
    try:
        return kind(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{variable} must be a number, not {raw!r}") from exc
