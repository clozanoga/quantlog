from __future__ import annotations

import hashlib
import io
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

import quantlog
from quantlog import ConfigurationError, LoggingConfig, event, get_logger
from quantlog.runtime import QuantHandler

log = get_logger("tests.configure")


def test_import_and_get_logger_write_no_files(tmp_path: Path) -> None:
    script = ("import quantlog\n"
              "log = quantlog.get_logger('lib.module')\n"
              "log.info('not shown')\n"
              "log.warning('last resort')\n")
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True,
                            text=True, check=True)
    assert list(tmp_path.iterdir()) == []
    assert "last resort" in result.stderr and "not shown" not in result.stderr


@pytest.mark.parametrize("arguments, message", [
    ({"mode": "prod"}, "mode must be one of"),
    ({"env": "staging"}, "env must be one of"),
    ({"service": " "}, "service must not be empty"),
])
def test_configure_refuses_bad_identity(configure_run, arguments: dict, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        configure_run(**arguments)


def test_prod_refuses_relative_paths(configure_run) -> None:
    with pytest.raises(ConfigurationError, match="dir must be an absolute path in prod"):
        configure_run(env="prod", mode="live", config=LoggingConfig(dir="logs"))
    with pytest.raises(ConfigurationError, match="ledger_dir must be an absolute path"):
        configure_run(env="prod", mode="live", config=LoggingConfig(ledger_dir="ledger"))


def test_configure_again_replaces_and_never_stacks(configure_run) -> None:
    first = configure_run()
    second = configure_run()
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, QuantHandler)]
    assert len(handlers) == 1
    assert first.run_id != second.run_id
    event(log, "market.data_loaded", "once")
    assert len(second.events("market.data_loaded")) == 1
    assert first.events("market.data_loaded") == []


def test_shutdown_restores_levels_and_removes_the_handler(configure_run) -> None:
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    urllib3 = logging.getLogger("urllib3")
    urllib3.setLevel(logging.NOTSET)
    configure_run(config=LoggingConfig(console="off", levels={"custom.lib": "ERROR"}))
    assert root.level == logging.DEBUG
    assert urllib3.level == logging.WARNING
    assert logging.getLogger("custom.lib").level == logging.ERROR
    quantlog.shutdown()
    assert root.level == logging.WARNING
    assert urllib3.level == logging.NOTSET
    assert not any(isinstance(h, QuantHandler) for h in root.handlers)
    assert not quantlog.is_configured()


def test_environment_variables_override_the_config(configure_run,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUANTLOG_LEVEL", "WARNING")
    run = configure_run()
    log.info("hidden")
    log.warning("shown")
    assert [r["msg"] for r in run.records if r["logger"] == log.name] == ["shown"]


def test_from_toml_reads_both_tables_and_rejects_unknown_keys(tmp_path: Path,
                                                             monkeypatch) -> None:
    good = tmp_path / "good.toml"
    good.write_text('[logging]\nlevel = "info"\nconsole = "json"\ndir = "/var/log/q/{service}"\n'
                    'queue_size = 500\n[logging.levels]\n"a.b" = "error"\n'
                    '[logging.redact]\nkeys = ["pin"]\n[ledger]\ndir = "/var/lib/q"\n'
                    '[exchange]\nignored = true\n')
    monkeypatch.setenv("QUANTLOG_QUEUE_SIZE", "750")
    config = LoggingConfig.from_toml(good)
    assert (config.level, config.console, config.dir, config.queue_size) == (
        "info", "json", "/var/log/q/{service}", 750)
    assert config.levels == {"a.b": "error"}
    assert config.redact_keys == ("pin",)
    assert config.ledger_dir == "/var/lib/q"

    bad = tmp_path / "bad.toml"
    bad.write_text('[logging]\nlevle = "INFO"\n')
    with pytest.raises(ConfigurationError, match="unknown \\[logging\\] keys: levle"):
        LoggingConfig.from_toml(bad)
    with pytest.raises(ConfigurationError, match="cannot read"):
        LoggingConfig.from_toml(tmp_path / "missing.toml")


@pytest.mark.parametrize("config, message", [
    (LoggingConfig(console="pretty"), "console must be one of"),
    (LoggingConfig(level="LOUD"), "level must be one of"),
    (LoggingConfig(queue_size=0), "queue_size"),
    (LoggingConfig(float_digits=40), "float_digits"),
    (LoggingConfig(levels={"x": "LOUD"}), "levels.x"),
])
def test_bad_values_are_refused(config: LoggingConfig, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        config.resolved(env="dev", mode="test")


def test_resolved_defaults_follow_env_and_mode() -> None:
    prod = LoggingConfig().resolved(env="prod", mode="live")
    dev = LoggingConfig().resolved(env="dev", mode="live")
    test = LoggingConfig().resolved(env="prod", mode="test")
    assert (prod.level, prod.validation) == ("INFO", "tag")
    assert (dev.level, dev.validation) == ("DEBUG", "raise")
    assert test.validation == "raise"
    assert prod.levels["urllib3"] == "WARNING"


def test_dir_placeholders_and_per_run_file(configure_run, tmp_path: Path) -> None:
    run = configure_run(config=LoggingConfig(console="off", dir=str(tmp_path / "{service}")))
    path = quantlog.log_file()
    assert path == tmp_path / "svc" / f"{run.run_id}.jsonl"
    quantlog.shutdown()
    events = [json.loads(line)["event"] for line in path.read_text().splitlines()]
    assert events == ["system.run_started", "system.run_stopped"]


def test_console_auto_is_json_off_a_terminal_and_text_when_asked(configure_run) -> None:
    stream = io.StringIO()
    configure_run(mode="backtest", stream=stream, config=LoggingConfig(console="auto"))
    log.warning("hello")
    quantlog.flush()
    assert json.loads(stream.getvalue().splitlines()[0])["event"] == "system.run_started"

    stream = io.StringIO()
    configure_run(mode="backtest", stream=stream, config=LoggingConfig(console="text"))
    log.warning("hello")
    quantlog.flush()
    line = stream.getvalue().splitlines()[-1]
    assert "WARNING" in line and "[tests.configure] — hello" in line


def test_console_auto_is_off_in_test_mode(configure_run) -> None:
    stream = io.StringIO()
    configure_run(stream=stream, config=LoggingConfig(console="auto"))
    log.warning("hello")
    assert stream.getvalue() == ""


def test_run_started_carries_config_hashes_and_identity(configure_run, tmp_path: Path) -> None:
    config_file = tmp_path / "SOLUSDT.toml"
    config_file.write_text("pair = 'SOL-USDT'\n")
    run = configure_run(config_files=[config_file], version="1.4.0")
    started, = run.events("system.run_started")
    assert started["payload"]["config_sha256"] == {
        str(config_file): hashlib.sha256(config_file.read_bytes()).hexdigest()}
    assert (started["service"], started["strategy"], started["version"]) == (
        "svc", "strat", "1.4.0")
    assert started["run_id"] == run.run_id
