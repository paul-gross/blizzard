"""Stand-ins for the runner host's infrastructure and serving roots, with the disk area added."""

# exemplar: bzh:dependency-injection — a stand-in adds its area through the host infrastructure's ``extend`` hook and
# registers nothing over the host process; only the edge registrar ``runner/edge_wiring.py`` registers at a root.

from __future__ import annotations

from blizzard.foundation.clock import IClock, IMonotonicClock
from blizzard.foundation.registry.internal.recording import RecordingRegistry
from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.runner import host_root as production
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.composition import (
    build_host_process,
)
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_root import OpenedHost, open_host, open_host_infrastructure
from blizzard.runner.hosting.reconcile import (
    HostRunnerRoster,
)
from blizzard.runner.hub.host_options import HostHubOptions
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing
from exemplar.runner.disk import wiring as disk


def open_infrastructure(
    config: RunnerConfig,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    runtime: runner_wiring.HostRuntimeOptions,
    hub_options: HostHubOptions,
    tracing_options: HostTracingOptions,
    *,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    roster: HostRunnerRoster,
    host_config: HostConfig,
    settings_in_force: bool,
    store_hosts: bool,
    lent_tracing: LentPlatformTracing | None = None,
) -> OwnedChild:
    """Open the host infrastructure with the disk area over the caller's borrowed inputs."""
    return open_host_infrastructure(
        config,
        clock,
        monotonic_clock,
        runtime,
        hub_options,
        tracing_options,
        tick_in_force=tick_in_force,
        roster=roster,
        host_config=host_config,
        settings_in_force=settings_in_force,
        store_hosts=store_hosts,
        lent_tracing=lent_tracing,
        extend=disk.register,
    )


def open_serving(host_config: HostConfig) -> OpenedHost:
    """Build the host process with the disk area in its infrastructure, then open it as production does, the serving
    root owning that infrastructure."""
    host = build_host_process(host_config, extend=disk.register)
    return open_host(host, host_config)


def host_free_registered(*, stored: bool) -> RecordingRegistry:
    """What the graph an app built without a host root declares, with the disk reader declared absent; production adds
    that line to its own ``host_free_registered``."""
    registry = production.host_free_registered(stored=stored)
    disk.register_absent(registry)
    return registry
