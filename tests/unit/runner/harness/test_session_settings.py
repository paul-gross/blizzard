from concurrent.futures import Executor
from dataclasses import FrozenInstanceError, replace

import pytest

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.claude_code_adapter import adapter as claude_code_adapter
from tests.support.runner_fakes import FakeProbe
from winter_fleet.foundation.clock import SystemMonotonicClock
from winter_fleet.foundation.harness_telemetry_outcome import HarnessTelemetryOutcome
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryPlan
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.opencode.adapter import OpenCodeAdapter
from winter_fleet.runner.harness.session_settings import SessionEnvironment, SessionSettings
from winter_fleet.runner.process.child_env import AllowlistedEnv

SHARED_HOME_KEYS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
CLAUDE_CODE_HOME_KEYS = ("CLAUDE_CONFIG_DIR",)
OPENCODE_HOME_KEYS = ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR")
EVERY_HOME_KEY = (*SHARED_HOME_KEYS, *CLAUDE_CODE_HOME_KEYS, *OPENCODE_HOME_KEYS)


def rehomed(settings: SessionSettings) -> dict[str, str]:
    """Resume ``settings`` over a session whose environment set every binding's home key."""
    origin = replace(settings, environment=SessionEnvironment(tuple((k, "session") for k in EVERY_HOME_KEY), "/bin/sh"))
    current = replace(settings, environment=SessionEnvironment(tuple((k, "launch") for k in EVERY_HOME_KEY), "/bin/sh"))
    return current.resumed(origin, None).environment.variables


def expected(own: tuple[str, ...]) -> dict[str, str]:
    return {key: "session" if key in (*SHARED_HOME_KEYS, *own) else "launch" for key in EVERY_HOME_KEY}


def test_session_stamps_are_frozen_values() -> None:
    stamps = SessionSettings("provider/model", "high", "200k", environment=SessionEnvironment((), "/bin/bash"))
    assert stamps == SessionSettings("provider/model", "high", "200k", environment=SessionEnvironment((), "/bin/bash"))
    with pytest.raises(FrozenInstanceError):
        stamps.__setattr__("model", "other")


def test_judge_combines_session_location_with_current_launch_values() -> None:
    old = SessionSettings(
        binary="old-bin",
        config_dir="old-home",
        settings_path="old-settings",
        settings_argv=("old-arg",),
        bundle_path="old-bundle",
        transcript_root="old-transcripts",
        driver_command=("old-driver",),
        environment=SessionEnvironment((("PATH", "old-path"), ("HOME", "old-home")), "/old-shell"),
        model_aliases=(("tier", "old-model"),),
        prompt_prefix="old-prompt",
    )
    current = SessionSettings(
        binary="new-bin",
        config_dir="new-home",
        settings_path="new-settings",
        settings_argv=("new-arg",),
        bundle_path="new-bundle",
        transcript_root="new-transcripts",
        driver_command=("new-driver",),
        environment=SessionEnvironment((("PATH", "new-path"), ("HOME", "new-home")), "/new-shell"),
        model_aliases=(("tier", "new-model"),),
        prompt_prefix="new-prompt",
        telemetry=HarnessTelemetryPlan(traces=HarnessTelemetryOutcome.CAPTURED),
    )
    judge = current.resumed(old, None)
    assert (judge.binary, judge.config_dir, judge.settings_path, judge.settings_argv) == (
        "new-bin",
        "new-home",
        "new-settings",
        ("new-arg",),
    )
    assert (judge.bundle_path, judge.transcript_root, judge.driver_command) == (
        "new-bundle",
        "old-transcripts",
        ("new-driver",),
    )
    assert judge.environment.variables == {"PATH": "new-path", "HOME": "old-home"}
    assert judge.environment.shell == "/new-shell"
    assert judge.model_aliases == current.model_aliases
    assert judge.prompt_prefix == "new-prompt"
    assert judge.telemetry == current.telemetry


def test_judge_restores_absent_session_home_variables_without_losing_current_profile() -> None:
    origin = SessionSettings(
        environment=SessionEnvironment((("XDG_DATA_HOME", "/old/data"),), "/old/shell"),
    )
    current = SessionSettings(
        environment=SessionEnvironment(
            (("HOME", "/new/home"), ("XDG_DATA_HOME", "/new/data"), ("PATH", "/new/bin")), "/new/shell"
        ),
    )

    judge = current.resumed(origin, None)

    assert judge.environment.variables == {"XDG_DATA_HOME": "/old/data", "PATH": "/new/bin"}
    assert judge.environment.shell == "/new/shell"


def test_a_claude_code_resume_rehomes_the_shared_keys_and_its_own_but_no_opencode_key(spawn_executor: Executor) -> None:
    settings = claude_code_adapter(spawn_executor).launch_settings()

    assert rehomed(settings) == expected(CLAUDE_CODE_HOME_KEYS)


def test_an_opencode_resume_rehomes_the_shared_keys_and_its_own_but_no_claude_code_key(
    spawn_executor: Executor,
) -> None:
    probe = FakeProbe()
    settings = OpenCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary="opencode",
        process=probe,
        monotonic_clock=SystemMonotonicClock(),
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    ).launch_settings()

    assert rehomed(settings) == expected(OPENCODE_HOME_KEYS)


def test_a_launch_naming_no_binding_keys_rehomes_only_the_shared_keys() -> None:
    assert rehomed(SessionSettings(environment=SessionEnvironment((), "/bin/sh"))) == expected(())


@pytest.mark.parametrize("has_origin", [True, False])
@pytest.mark.parametrize("recorded_root", ["/recorded", None])
def test_resumed_takes_the_origins_locating_values_then_the_recorded_root(
    has_origin: bool, recorded_root: str | None
) -> None:
    current = SessionSettings(
        environment=SessionEnvironment((("HOME", "/new/home"), ("PATH", "/new/bin")), "/bin/sh"),
        transcript_root="/configured",
    )
    origin = SessionSettings(
        environment=SessionEnvironment((("HOME", "/old/home"),), "/bin/sh"), transcript_root="/origin"
    )

    resumed = current.resumed(origin if has_origin else None, recorded_root)

    assert resumed.environment.variables == (
        {"HOME": "/old/home", "PATH": "/new/bin"} if has_origin else {"HOME": "/new/home", "PATH": "/new/bin"}
    )
    assert resumed.transcript_root == (recorded_root or ("/origin" if has_origin else "/configured"))
