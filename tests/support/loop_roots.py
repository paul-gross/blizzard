"""Tests as their own composition roots for the loop: the production loop providers over a test's runner graph."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from blizzard.foundation.platform_tracing.tracer import IPlatformTracer
from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.runner.cli import runtime as cli_runtime
from blizzard.runner.composition import HostProcess, IRunnerDrivers, RunnerChildStores, RunnerProcess
from blizzard.runner.config import RunnerConfig
from blizzard.runner.environments.workspaces import HostWorkspaces
from blizzard.runner.harness.harness_set import HarnessSet
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.lifecycle.internal.runner_release import environment_release
from blizzard.runner.loop import context as loop
from blizzard.runner.loop.wake import WakeSignals
from blizzard.runner.loop_wiring import (
    IVerifiableHubClient,
    LoopContextFactory,
    RunnerStepper,
    loop_context_factory,
)
from blizzard.runner.tracing.platform import identity_stamp


def workspaces_of(graph: RunnerProcess) -> HostWorkspaces:
    """The host's workspaces, as ``graph``'s runner child resolves them."""
    return graph.host.infrastructure.resolver.get(HostWorkspaces)


def tracer_of(graph: RunnerProcess) -> IPlatformTracer:
    """The host's platform tracer, stamped as ``graph``'s runner."""
    return graph.host.platform_tracing.stamped(identity_stamp(graph.identity))


def loop_context_factory_of(graph: RunnerProcess) -> LoopContextFactory:
    """The production factory provider over ``graph``'s own fields, so a replaced field reaches the context."""
    return loop_context_factory(
        RunnerChildStores(graph.stores, graph.connections, graph.external_usage_attempts),
        graph.host.host_stores,
        graph.clock,
        graph.process,
        graph.children,
        graph.host.platform_tracing,
        graph.host.zone,
        graph.host.host_registration,
        workspaces_of(graph),
        graph.identity,
        graph.identity_verdict,
        graph.hub_token,
        graph.flags,
        graph.hub_version,
        graph.settings_seed,
        graph.harness_sets,
        graph.events,
        graph.trace_settings,
        environment_release(graph.stores.environments, graph.clock, workspaces_of(graph), graph.events),
    )


def loop_context_of(
    graph: RunnerProcess,
    config: RunnerConfig,
    hub: IVerifiableHubClient,
    *,
    tracer: IPlatformTracer | None = None,
    harness_set: HarnessSet | None = None,
    runner_prompt: str | None = None,
) -> loop.LoopContext:
    """One context over ``graph``, under its current harness set unless ``harness_set`` is given."""
    return loop_context_factory_of(graph).build(
        config,
        hub,
        harness_set=harness_set or graph.harness_sets.current,
        tracer=tracer,
        runner_prompt=runner_prompt,
    )


def stepper_of(
    graph: RunnerProcess, config: RunnerConfig | None = None, *, timeout: Callable[[], float] = lambda: 30.0
) -> RunnerStepper:
    """A stepper over ``graph``'s own fields, owned by the caller; ``config``, else the graph's, is its start config."""
    return RunnerStepper(
        config or graph.config,
        settings_reader=graph.settings_reader,
        harness_key=graph.harness_key,
        harness_sets=graph.harness_sets,
        lease_records=graph.stores.lease_record,
        liveness=graph.stores.liveness,
        hub_token=graph.hub_token,
        platform_tracing=graph.host.platform_tracing,
        tracer=tracer_of(graph),
        trace_sweep=graph.trace_sweep,
        clock=graph.clock,
        monotonic_clock=graph.host.monotonic_clock,
        contexts=loop_context_factory_of(graph),
        timeout=timeout,
    )


def runner_threads(host: HostProcess, stepper: RunnerStepper) -> IRunnerDrivers:
    """The ``host`` verb's timed drivers over ``stepper``, from ``host``'s registrations."""
    resolver = host.infrastructure.resolver
    return cli_runtime.build_runner_threads(
        stepper,
        reader=resolver.get(HostSettingsReader),
        wakes=resolver.get(WakeSignals),
        clock=host.monotonic_clock,
    )


def patch_tick(monkeypatch: pytest.MonkeyPatch, fake: Callable[[RunnerProcess], None]) -> None:
    """Stand ``fake`` in for the pass ``runner tick`` runs here, handing it the runner the child composed."""

    def stood_in(child: OwnedChild) -> None:
        fake(child.resolver.get(RunnerProcess))

    monkeypatch.setattr(cli_runtime, "tick_once", stood_in)
