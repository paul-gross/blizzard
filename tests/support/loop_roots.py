"""Tests as their own composition roots for the loop: the production loop providers over a test's runner graph."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from tests.support.composed_host import remember_child, runner_child, runner_get
from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver
from winter_fleet.runner.cli import runtime as cli_runtime
from winter_fleet.runner.cli import tick_stopped
from winter_fleet.runner.composition import (
    HostProcess,
    RunnerHarnessKey,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.harness.harness_set import HarnessSet, HarnessSets
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.ports import (
    IRunnerDrivers,
)
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.loop import context as loop
from winter_fleet.runner.loop.wake import WakeSignals
from winter_fleet.runner.loop_wiring import (
    IVerifiableHubClient,
    LoopContextFactory,
    RunnerStepper,
    loop_context_factory,
)
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.stores import RunnerStores
from winter_fleet.runner.tracing.platform import identity_stamp
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep

#: An override :func:`stepper_of` leaves to the runner's child.
_CHILDS: Any = object()


def workspaces_of(graph: RunnerProcess) -> HostWorkspaces:
    """The host's workspaces, as ``graph``'s runner child resolves them."""
    return runner_get(graph, HostWorkspaces)


def tracer_of(graph: RunnerProcess) -> IPlatformTracer:
    """The host's platform tracer, stamped as ``graph``'s runner."""
    return runner_get(graph, IPlatformTracing).stamped(identity_stamp(graph.identity))


def provided[T](provider: Callable[..., T], resolver: Resolver) -> T:
    """``provider`` called afresh with each of its parameters as ``resolver`` resolves its annotation."""
    parameters = inspect.signature(provider, eval_str=True).parameters.values()
    return provider(*(resolver.get(parameter.annotation) for parameter in parameters))


def loop_context_factory_of(graph: RunnerProcess) -> LoopContextFactory:
    """A fresh production factory over what ``graph``'s child resolves, owned by the caller."""
    return provided(loop_context_factory, runner_child(graph).resolver)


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
        harness_set=harness_set or runner_get(graph, HarnessSets).current,
        tracer=tracer,
        runner_prompt=runner_prompt,
    )


def stepper_of(
    graph: RunnerProcess,
    config: RunnerConfig | None = None,
    *,
    timeout: Callable[[], float] = lambda: 30.0,
    trace_sweep: LeaseTraceSweep | None = _CHILDS,
    settings_reader: RunnerSettingsReader | None = _CHILDS,
) -> RunnerStepper:
    """A stepper over what ``graph``'s child resolves, owned by the caller; ``config``, else the graph's, is its start
    config, and ``trace_sweep`` and ``settings_reader`` stand in for the child's own when given."""
    resolver = runner_child(graph).resolver
    stores = resolver.get(RunnerStores)
    return RunnerStepper(
        config or resolver.get(BuiltRunner).config,
        settings_reader=resolver.get(RunnerSettingsReader | None) if settings_reader is _CHILDS else settings_reader,
        harness_key=resolver.get(RunnerHarnessKey),
        harness_sets=resolver.get(HarnessSets),
        lease_records=stores.lease_record,
        liveness=stores.liveness,
        hub_token=resolver.get(HubTokenHolder),
        platform_tracing=resolver.get(IPlatformTracing),
        tracer=tracer_of(graph),
        trace_sweep=resolver.get(LeaseTraceSweep | None) if trace_sweep is _CHILDS else trace_sweep,
        clock=resolver.get(IClock),
        monotonic_clock=resolver.get(IMonotonicClock),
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
        clock=resolver.get(IMonotonicClock),
    )


def patch_tick(monkeypatch: pytest.MonkeyPatch, fake: Callable[[RunnerProcess], None]) -> None:
    """Stand ``fake`` in for the pass ``runner tick`` runs here, handing it the runner the child composed."""

    def stood_in(child: OwnedChild) -> None:
        runner = child.resolver.get(RunnerProcess)
        remember_child(runner, child)
        fake(runner)

    monkeypatch.setattr(tick_stopped, "tick_once", stood_in)
