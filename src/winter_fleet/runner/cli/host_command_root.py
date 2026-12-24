"""The runner's root for a verb acting on a stopped host: one container on the host's ``PROCESS`` lifetime over the
host's store graph, beside the verb's own areas.

It composes the store engine, the host store graph, the host's settings reader and record services, the seed of its
records and their reads, its mark images, its sealed hub tokens and their keys, the runner settings adapters, the
hosted-runner seeder and the host's roster. It composes areas and registers nothing itself."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from winter_fleet.cli import command_root
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.platform_tracing import wiring as platform_tracing
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.foundation.registry.interface import Registry, port
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from winter_fleet.runner import wiring as runner_wiring
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_root import register_host_store_graph
from winter_fleet.runner.hub import wiring as hub
from winter_fleet.runner.marks import wiring as marks
from winter_fleet.runner.process import wiring as process
from winter_fleet.runner.store import wiring as store

#: The owner id of a stopped host's command container.
HOST_COMMAND_OWNER = "host command"


def _store_graph_area(registry: Registry) -> None:
    register_host_store_graph(registry)


#: The areas every opening composes, before the verb's own.
AREAS: tuple[command_root.Area, ...] = (
    runner_wiring.register_store_host_contexts,
    platform_tracing.register,
    store.register_host_infrastructure,
    process.register_process_probe,
    _store_graph_area,
    marks.register_host_infrastructure,
    runner_wiring.register_host_settings,
    hub.register_host_tokens,
    runner_wiring.register_host_token_keys,
    store.register_runner_settings_adapters,
    runner_wiring.register_hosted_runner_seeder,
)


def host_command_values(
    host_config: HostConfig, *, clock: IClock, environ: Mapping[str, str], values: Sequence[ScopeValue[Any]] = ()
) -> ScopeValues:
    """The borrowed values the root opens on: ``host_config`` and its own view, the carrier's wall ``clock``, the
    process ``environ``, disabled platform tracing, and the verb's ``values``. The host's token keys resolve at their
    first use, so a verb refuses a key only where it needs one."""
    return ScopeValues(
        (
            supply(port(HostConfig), host_config),
            supply(port(RunnerConfig), host_config.host_view()),
            supply(port(IClock), clock),
            supply(
                port(runner_wiring.HostRuntimeOptions),
                runner_wiring.HostRuntimeOptions(environ, defer_token_keys=True),
            ),
            supply(port(IPlatformTracing), DisabledPlatformTracing()),
            *values,
        )
    )


def borrowed[T](key: type[T], value: T) -> ScopeValue[T]:
    """``value`` borrowed as ``key``, for a verb's ``values``."""
    return supply(port(key), value)


@contextmanager
def host_command_root(
    host_config: HostConfig,
    *,
    clock: IClock,
    environ: Mapping[str, str],
    collaborators: Mapping[str, type[object]],
    areas: Sequence[command_root.Area] = (),
    values: Sequence[ScopeValue[Any]] = (),
) -> Generator[dict[str, object]]:
    """Open one container over ``host_config``'s store with ``areas`` beside the root's own; yield ``collaborators``
    by name.

    Each is resolved as the root opens. The container, and the engine it acquired, closes when the block ends, on
    success and on failure, a failed opening included."""
    container = build_container(
        command_root.registered((*AREAS, *areas)),
        HOST_LIFETIMES,
        owner=HOST_COMMAND_OWNER,
        values=host_command_values(host_config, clock=clock, environ=environ, values=values),
    )
    with command_root.closing_after(container.close):
        yield {name: container.resolver.get(wanted) for name, wanted in collaborators.items()}
