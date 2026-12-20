"""``AppRunnerStart``'s own startup steps, driven through ``run_startup_steps`` (unit tier)."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tests.support.host_runner_graph import FakeRunner, FakeWiring, Rig, host_rig
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.runner.api.wiring import HostRunnerRegistry
from winter_fleet.runner.app import AppRunnerStart
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.ports import (
    IRunnerStart,
    RunnerStartFailed,
)
from winter_fleet.runner.hosting.reconcile import (
    LiveRunner,
    run_startup_steps,
)
from winter_fleet.runner.loop_wiring import ResumeMarking


@pytest.fixture
def rig() -> Generator[Rig]:
    rig = host_rig()
    try:
        yield rig
    finally:
        rig.root.close()


def _refused(live: LiveRunner[FakeWiring, ResumeMarking]) -> RunnerStartFailed:
    app_start = AppRunnerStart(cast("HostRunnerRegistry", object()))
    start = cast("IRunnerStart[FakeWiring, ResumeMarking]", app_start)
    with pytest.raises(RunnerStartFailed) as refused:
        run_startup_steps(live, start)
    return refused.value


def _live(child: OwnedChild | None) -> LiveRunner[FakeWiring, ResumeMarking]:
    runner = cast("RunnerProcess", FakeRunner("rn_1"))
    return LiveRunner(runner, cast("ResumeMarking", object()), child=child)


def test_a_missing_worker_shell_fails_the_start_naming_the_runner(rig: Rig, tmp_path: Path) -> None:
    config = SimpleNamespace(
        name="alpha",
        root=tmp_path,
        hub_token="",
        hub_url="http://hub.invalid",
        flags={},
        worker_shell=str(tmp_path / "no-such-shell"),
    )
    child = rig.root.runners.open_runner(BuiltRunner("rn_1", cast("RunnerConfig", config)))

    refused = _refused(_live(child))

    assert refused.step == "worker_shell"
    assert isinstance(refused.__cause__, ConfigError)
    assert "runner alpha:" in str(refused.__cause__)


def test_a_runner_with_no_child_fails_at_the_worker_shell_step() -> None:
    refused = _refused(_live(None))

    assert refused.step == "worker_shell"
    assert "need the runner's child" in refused.error
