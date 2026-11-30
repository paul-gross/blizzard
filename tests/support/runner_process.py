"""A runner that owns the host of one it stands on, for the tests that take a runner rather than an opened host."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Unpack

from blizzard.runner.composition import RunnerProcess
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_root import StandaloneOptions, open_standalone


@dataclass(frozen=True)
class StandaloneRunner(RunnerProcess):
    """Closing it closes its child, the host root and the host, each once."""

    closes: Callable[[], None] = lambda: None

    def close(self) -> None:
        self.closes()


def build_runner_process(
    host_config: HostConfig, built: BuiltRunner, **options: Unpack[StandaloneOptions]
) -> StandaloneRunner:
    """``built``'s runner on a host of one, opened by :func:`open_standalone` under ``options``."""
    opened = open_standalone(host_config, built, **options)
    (runner,) = opened.runners
    held = {field.name: getattr(runner, field.name) for field in fields(runner)}
    return StandaloneRunner(**held, closes=opened.close)
