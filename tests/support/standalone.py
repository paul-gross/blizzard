"""A standalone runner over one :class:`RunnerConfig`, for the tests that drive a single runner: the host file and
the runner the production standalone opener takes, derived from that config."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import NamedTuple, Unpack

from tests.support.composed_host import remember_child
from tests.support.runner_fakes import FIXTURE_RUNNER_ID
from tests.support.runner_process import StandaloneRunner, build_runner_process
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.runner.app import HostedApp, build_hosted_app
from winter_fleet.runner.composition import HostProcess
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_root import OpenedHost, StandaloneOptions, open_standalone
from winter_fleet.runner.loop_wiring import tick_once


class Standalone(NamedTuple):
    """A host file and one of its runners, which a standalone opening takes."""

    host_config: HostConfig
    built: BuiltRunner


def standalone_of(config: RunnerConfig, runner_id: str | None = None) -> Standalone:
    """The host file ``config``'s runner stands alone on, and the runner, bound to ``runner_id``, else to the id
    ``config`` carries, else to the fixture runner."""
    built = BuiltRunner(runner_id or config.runner_id or FIXTURE_RUNNER_ID, config)
    return Standalone(HostConfig(root=config.root, db_url=config.db_url), built)


def standalone_runner(
    config: RunnerConfig, *, runner_id: str | None = None, **options: Unpack[StandaloneOptions]
) -> StandaloneRunner:
    """``config``'s runner on a host of one, through the production opener; closing it closes the host too."""
    standalone = standalone_of(config, runner_id)
    return build_runner_process(standalone.host_config, standalone.built, **options)


def open_standalone_of(
    config: RunnerConfig,
    *,
    runner_id: str | None = None,
    host_config: HostConfig | None = None,
    **options: Unpack[StandaloneOptions],
) -> OpenedHost:
    """``config``'s runner opened on a host of one, its child not yet served; ``host_config``, else the one derived
    from ``config``, is the host's."""
    standalone = standalone_of(config, runner_id)
    opened = open_standalone(host_config or standalone.host_config, standalone.built, **options)
    for runner, child in zip(opened.runners, opened.children, strict=True):
        remember_child(runner, child)
    return opened


@contextmanager
def standalone_child(
    config: RunnerConfig, *, runner_id: str | None = None, **options: Unpack[StandaloneOptions]
) -> Generator[OwnedChild]:
    """``config``'s runner child on a host of one, closed on exit."""
    opened = open_standalone_of(config, runner_id=runner_id, **options)
    try:
        (child,) = opened.children
        yield child
    finally:
        opened.close()


def tick_standalone(config: RunnerConfig, *, runner_id: str | None = None) -> None:
    """One tick over a standalone opening of ``config``'s runner."""
    with standalone_child(config, runner_id=runner_id) as child:
        tick_once(child)


def hosted_app(
    config: RunnerConfig, *, runner_id: str | None = None, **options: Unpack[StandaloneOptions]
) -> HostedApp:
    """The served app over ``config``'s runner on a host of one; closing the app closes the host."""
    return build_hosted_app(config, open_standalone_of(config, runner_id=runner_id, **options))


def held_host_config(host: HostProcess) -> HostConfig:
    """The ``HostConfig`` ``host`` was built from, the one a further root over it attaches with."""
    return host.infrastructure.resolver.get(HostConfig)
