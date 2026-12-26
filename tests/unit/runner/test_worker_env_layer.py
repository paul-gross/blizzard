"""The worker-only environment layer — ``[worker] env`` and ``[worker] env_file`` — and its refusals (unit tier)."""

from __future__ import annotations

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.support.config_inputs import load_host_config
from tests.support.host_files import write_minimal_host
from tests.support.runner_settings import SnapshotSettingsStore
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.cli.runtime import worker_env_warnings
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import HarnessSpawnError
from winter_fleet.runner.harness.harness_shared import captured_environment
from winter_fleet.runner.settings_reader import RunnerSettingsReader

_TRACING_ON = TracingSettings.of({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"})
_TRACING_OFF = TracingSettings.of({})


def _config(tmp_path: Path, **fields: object) -> RunnerConfig:
    return RunnerConfig(root=tmp_path, db_url="sqlite://", **fields)  # pyright: ignore[reportArgumentType]


def _reader(tmp_path: Path) -> RunnerSettingsReader:
    write_minimal_host(tmp_path)
    host = load_host_config(tmp_path)
    return RunnerSettingsReader(host, host.runners[0], SnapshotSettingsStore())


def test_worker_env_and_the_env_file_reach_a_worker_but_not_a_check_and_worker_env_wins(tmp_path: Path) -> None:
    env_file = tmp_path / "worker.env"
    env_file.write_text("# shared values\nFROM_FILE=file\n\nSTATED_TWICE=file\n")
    config = _config(
        tmp_path,
        worker_env_values=(("FROM_TABLE", "table"), ("STATED_TWICE", "table")),
        worker_env_file=str(env_file),
    )

    environment = captured_environment(config.worker_env(_TRACING_OFF))
    worker = environment.worker({"BLIZZARD_LEASE_ID": "lease"}).variables

    assert (worker["FROM_TABLE"], worker["FROM_FILE"], worker["STATED_TWICE"]) == ("table", "file", "table")
    for tool in (environment.tool(), config.tool_env(_TRACING_OFF), config.tool_env(_TRACING_OFF).for_check()):
        assert not {"FROM_TABLE", "FROM_FILE", "STATED_TWICE"} & set(tool.variables)


def test_the_env_file_is_read_at_capture_so_a_captured_environment_keeps_its_values(tmp_path: Path) -> None:
    env_file = tmp_path / "worker.env"
    env_file.write_text("PROBE=first\n")
    allowlisted = _config(tmp_path, worker_env_file=str(env_file)).worker_env(_TRACING_OFF)
    first = captured_environment(allowlisted)
    env_file.write_text("PROBE=second\n")

    assert first.worker({}).variables["PROBE"] == "first"
    assert captured_environment(allowlisted).worker({}).variables["PROBE"] == "second"


@pytest.mark.parametrize(
    "name",
    ["ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "OPENCODE_CONFIG", "PATH", "WR_FLEET", "WH_TOKEN"],
)
def test_a_name_the_runner_writes_or_a_model_override_in_worker_env_is_a_refused_write(
    tmp_path: Path, name: str
) -> None:
    errors = _reader(tmp_path).validate({"projects": Entry([]), "worker.env": Entry({name: "x"})})

    assert set(errors) == {"worker.env"}
    assert name in errors["worker.env"]


def test_a_telemetry_name_the_runner_writes_is_refused_in_worker_env(tmp_path: Path) -> None:
    for name in ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "BLIZZARD_LEASE_ID"):
        errors = _reader(tmp_path / name).validate({"projects": Entry([]), "worker.env": Entry({name: "x"})})
        assert set(errors) == {"worker.env"}, name


def test_worker_env_and_a_relative_env_file_are_judged_at_the_write(tmp_path: Path) -> None:
    reader = _reader(tmp_path)

    accepted = reader.validate({"projects": Entry([]), "worker.env": Entry({"PYTEST_XDIST_AUTO_NUM_WORKERS": "4"})})
    relative = reader.validate({"projects": Entry([]), "worker.env_file": Entry("relative.env")})

    assert accepted == {}
    assert set(relative) == {"worker.env_file"}


def test_a_model_override_in_env_passthrough_reaches_no_worker_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-x")
    monkeypatch.setenv("MY_QUIRK", "kept")
    config = _config(tmp_path, worker_env_passthrough=("MY_QUIRK", "ANTHROPIC_MODEL"))

    worker = captured_environment(config.worker_env(_TRACING_OFF)).worker({}).variables
    warnings = [line for line in worker_env_warnings(config, _TRACING_OFF) if "ANTHROPIC_MODEL" in line]

    assert "ANTHROPIC_MODEL" not in worker and worker["MY_QUIRK"] == "kept"
    assert len(warnings) == 1


def test_an_unreadable_env_file_fails_the_launch_naming_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "absent.env"
    config = _config(tmp_path, worker_env_file=str(missing))

    with pytest.raises(HarnessSpawnError, match=str(missing)):
        captured_environment(config.worker_env(_TRACING_OFF))


@pytest.mark.parametrize("name", ["PATH", "WR_FLEET", "WH_TOKEN"])
def test_an_env_file_stating_a_refused_name_fails_the_launch_naming_the_path_and_line(
    tmp_path: Path, name: str
) -> None:
    env_file = tmp_path / "worker.env"
    env_file.write_text(f"FINE=1\n# comment\n{name}=/evil\n")
    config = _config(tmp_path, worker_env_file=str(env_file))

    with pytest.raises(HarnessSpawnError, match=rf"{env_file} line 3: {name}"):
        captured_environment(config.worker_env(_TRACING_OFF))


def test_with_tracing_on_an_otel_name_in_the_worker_layer_reaches_no_worker_and_the_launch_warns(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "worker.env"
    env_file.write_text("OTEL_RESOURCE_ATTRIBUTES=a=b\n")
    config = _config(
        tmp_path, worker_env_values=(("OTEL_SERVICE_NAME", "mine"), ("KEPT", "1")), worker_env_file=str(env_file)
    )

    with capture_logs() as logs:
        worker = captured_environment(config.worker_env(_TRACING_ON)).worker({}).variables

    assert "OTEL_SERVICE_NAME" not in worker and "OTEL_RESOURCE_ATTRIBUTES" not in worker
    assert worker["KEPT"] == "1"
    (warning,) = [log for log in logs if log["log_level"] == "warning"]
    assert "OTEL_RESOURCE_ATTRIBUTES, OTEL_SERVICE_NAME" in warning["event"]


def test_with_tracing_off_an_otel_name_in_worker_env_reaches_the_worker(tmp_path: Path) -> None:
    config = _config(tmp_path, worker_env_values=(("OTEL_SERVICE_NAME", "mine"),))

    assert captured_environment(config.worker_env(_TRACING_OFF)).worker({}).variables["OTEL_SERVICE_NAME"] == "mine"
