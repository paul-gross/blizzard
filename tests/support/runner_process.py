"""A runner that owns the host of one it stands on, for the tests that take a runner rather than an opened host."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Unpack

from tests.support.composed_host import remember_child
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_root import StandaloneOptions, open_standalone
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)


@dataclass(frozen=True, kw_only=True)
class StandaloneRunner(RunnerProcess):
    """A runner's roster entry with the host of one and the child it was composed in. Closing it closes its child,
    the host root and the host, each once."""

    host: HostProcess = field(repr=False)
    child: OwnedChild = field(repr=False)
    closes: Callable[[], None] = lambda: None

    def get[T](self, key: type[T]) -> T:
        """``key`` as the runner's child resolves it."""
        return self.child.resolver.get(key)

    def host_get[T](self, key: type[T]) -> T:
        """``key`` as the host's process scope resolves it."""
        return self.host.infrastructure.resolver.get(key)

    def close(self) -> None:
        self.closes()


def build_runner_process(
    host_config: HostConfig, built: BuiltRunner, **options: Unpack[StandaloneOptions]
) -> StandaloneRunner:
    """``built``'s runner on a host of one, opened by :func:`open_standalone` under ``options``."""
    opened = open_standalone(host_config, built, **options)
    (runner,) = opened.runners
    (child,) = opened.children
    held = {each.name: getattr(runner, each.name) for each in fields(runner)}
    standalone = StandaloneRunner(**held, host=opened.host, child=child, closes=opened.close)
    remember_child(standalone, child)
    return standalone
