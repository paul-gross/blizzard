"""The runner's root for one stopped store: one container on the host's ``PROCESS`` lifetime over a borrowed config.

It composes the store engine, the process probe and the invariant checker's bounded registrations beside the caller's
areas, and loads neither the host root nor the host composition. It composes areas and registers nothing itself."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager

from winter_fleet.cli import command_root
from winter_fleet.foundation.platform_tracing import wiring as platform_tracing
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.foundation.registry.interface import Registry, port
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner import wiring as runner_wiring
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.process import wiring as process
from winter_fleet.runner.status import wiring as status
from winter_fleet.runner.store import wiring as store


def _checker_area(registry: Registry) -> None:
    _audit, checker = store.register_invariant_checker(registry)
    status.register_invariant_port(registry, checker)


#: The areas every opening composes, before the caller's own.
AREAS: tuple[command_root.Area, ...] = (
    runner_wiring.register_config_context,
    platform_tracing.register,
    store.register_host_infrastructure,
    process.register_process_probe,
    _checker_area,
)


@contextmanager
def local_root(
    config: RunnerConfig,
    *,
    owner: str,
    collaborators: Mapping[str, type[object]],
    areas: Sequence[command_root.Area] = (),
) -> Generator[dict[str, object]]:
    """Open one container over ``config``'s store with ``areas`` beside the root's own; yield ``collaborators`` by name.

    Each is resolved as the root opens. The container, and the engine it acquired, closes when the block ends, on
    success and on failure, a failed opening included."""
    container = build_container(
        command_root.registered((*AREAS, *areas)),
        HOST_LIFETIMES,
        owner=owner,
        values=ScopeValues(
            (supply(port(RunnerConfig), config), supply(port(IPlatformTracing), DisabledPlatformTracing()))
        ),
    )
    with command_root.closing_after(container.close):
        yield {name: container.resolver.get(wanted) for name, wanted in collaborators.items()}
