"""A hosted runner's settings store over the host's command root, for tests that read or edit a runner's stored
settings record."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from tests.support.config_inputs import load_host_config
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.store.runner_bound import RunnerSettingsAdapters


@contextmanager
def runner_settings_store(root: Path, runner_id: str) -> Generator[IWriteRunnerSettings]:
    """``runner_id``'s settings store on the host at ``root``, open while the block runs."""
    with host_command_root(
        load_host_config(root),
        clock=SystemClock(),
        environ={},
        collaborators={"adapters": RunnerSettingsAdapters},
    ) as opened:
        adapters = opened["adapters"]
        assert isinstance(adapters, RunnerSettingsAdapters)
        _, settings = adapters.stores(runner_id)
        yield settings
