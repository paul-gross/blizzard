"""A host graph with its runners already composed over it, for the tests that drive a host's runners — their loops,
stores and settings — without opening the host root a served host composes them under; the same host opened under
the production host root with a child for each runner, for the tests that serve it; and the production host root
over a host, for the tests that start one more runner on it."""

from __future__ import annotations

import dataclasses
import functools
import inspect
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

import pytest

from tests.support.host_runner_graph import FakeResume, FakeWiring
from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.runner import composition, edge_wiring
from winter_fleet.runner.cli.runtime import host_tick_driver
from winter_fleet.runner.composition import (
    HostProcess,
    RunnerCompose,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.binding_selection import BindingSelection
from winter_fleet.runner.harness.bundle import BundleSnapshot
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_root import HostRoot, OpenedHost
from winter_fleet.runner.host_root import open_host as open_production_host
from winter_fleet.runner.host_settings_reader import HostSettingsInForce
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
    StartupNote,
)
from winter_fleet.runner.hosting.ports import (
    IAdmittedRunners,
    IHostRunnerHub,
    IReadRunnerNames,
    IRunnerStart,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerRoster,
    start_runner,
)
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.sealed_tokens import HubTokens
from winter_fleet.runner.loop.periodic_pass_driver import PeriodicPassDriver
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.loop.wake import WakeSignals
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.settings.authoring import HostSettingsApplication
from winter_fleet.runner.transactions import IHostTransactions


def host_runners(host: HostProcess) -> tuple[RunnerProcess, ...]:
    """The runners ``host``'s roster holds now."""
    return host.infrastructure.resolver.get(HostRunnerRoster).current()


def hold_runners(host: HostProcess, runners: tuple[RunnerProcess, ...]) -> None:
    """Hold ``runners`` as ``host``'s roster's runners."""
    host.infrastructure.resolver.get(HostRunnerRoster).hold(runners)


def host_get[T](host: HostProcess, key: type[T]) -> T:
    """``key`` as ``host``'s process scope resolves it."""
    return host.infrastructure.resolver.get(key)


def runner_get[T](runner: RunnerProcess, key: type[T]) -> T:
    """``key`` as the child ``runner`` was composed in resolves it."""
    return runner_child(runner).resolver.get(key)


def config_of(runner: RunnerProcess) -> RunnerConfig:
    """The config the child ``runner`` was composed in builds it from."""
    return runner_get(runner, BuiltRunner).config


def settings_application(host: composition.HostProcess) -> HostSettingsApplication | None:
    """``host``'s settings apply and export, ``None`` on a host that serves no settings. It covers the runners an app
    over ``host`` serves."""
    role = cast("type[HostSettingsApplication | None]", HostSettingsApplication | None)
    return host.infrastructure.resolver.get(role)


def build_host_process(
    host: HostConfig,
    runners: Sequence[BuiltRunner] = (),
    *,
    bundles: Mapping[str, BundleSnapshot | None] | None = None,
    selections: Mapping[str, BindingSelection] | None = None,
    publish_bundles: bool = False,
    environ: Mapping[str, str] | None = None,
    trace_exporter: ITraceExporter | None = None,
    **host_options: Any,
) -> HostProcess:
    """The host ``host`` declares, and each of ``runners`` composed over it in a child of its own under the options a
    boot would compose it with; closing the host closes them. ``host_options`` are
    :func:`~winter_fleet.runner.composition.build_host_process`'s."""
    process = composition.build_host_process(host, environ=environ, **host_options)
    compose = _compose(runners, bundles, selections, publish_bundles, environ, trace_exporter)
    try:
        root = HostRoot[Any, Any].serving(process, host, compose=compose)
        for built in runners:
            runner, child = root.runners.open_composed(built)
            _remember_child(runner, child)
            hold_runners(process, (*host_runners(process), runner))
    except BaseException:
        process.close()
        raise
    return process


#: The attribute each runner composed here carries the child it was opened in under. The child refers back to its
#: runner, so the pair is collected together once the test drops both; a table outside them would keep both alive.
_CHILD_ATTRIBUTE = "_composed_host_child"


def remember_child(runner: RunnerProcess, child: OwnedChild | None) -> None:
    """Record ``child`` as the one ``runner`` was composed in, for :func:`runner_child`."""
    _remember_child(runner, child)


def _remember_child(runner: RunnerProcess, child: OwnedChild | None) -> None:
    assert child is not None, f"runner {runner.runner_id} was composed in no child"
    object.__setattr__(runner, _CHILD_ATTRIBUTE, child)  # A frozen runner, annotated in test support only.


def runner_child(runner: RunnerProcess) -> OwnedChild:
    """The child ``runner`` was composed in by :func:`build_host_process`, :func:`open_host` or :func:`start_on`."""
    return cast("OwnedChild", getattr(runner, _CHILD_ATTRIBUTE))


def open_host(
    host: HostConfig,
    runners: Sequence[BuiltRunner] = (),
    *,
    bundles: Mapping[str, BundleSnapshot | None] | None = None,
    selections: Mapping[str, BindingSelection] | None = None,
    publish_bundles: bool = False,
    environ: Mapping[str, str] | None = None,
    trace_exporter: ITraceExporter | None = None,
    settings: bool = True,
    **host_options: Any,
) -> OpenedHost:
    """The host ``host`` declares, opened under the production host root with a child for each of ``runners``, each
    composed under the options a boot would compose it with; a served app over it serves each, and closing the opened
    host closes them, the root and the host. The arguments are :func:`build_host_process`'s."""
    process = composition.build_host_process(host, environ=environ, **host_options)
    compose = dataclasses.replace(
        _compose(runners, bundles, selections, publish_bundles, environ, trace_exporter), settings=settings
    )
    opened = open_production_host(process, host, runners, compose=compose)
    for runner, child in zip(opened.runners, opened.children, strict=True):
        _remember_child(runner, child)
    return opened


def _compose(
    runners: Sequence[BuiltRunner],
    bundles: Mapping[str, BundleSnapshot | None] | None,
    selections: Mapping[str, BindingSelection] | None,
    publish_bundles: bool,
    environ: Mapping[str, str] | None,
    trace_exporter: ITraceExporter | None,
) -> RunnerCompose:
    return RunnerCompose(
        publish=frozenset(built.id for built in runners) if publish_bundles else frozenset(),
        bundles=dict(bundles or {}),
        selections=dict(selections or {}),
        environ=environ,
        trace_exporter=trace_exporter,
    )


class _QuietStart:
    """The start seams a runner started on a served-app-free host reaches: no resume work, no scratch, nothing said."""

    def resume(self, runner: RunnerProcess, child: OwnedChild | None) -> FakeResume:
        return FakeResume()

    def check_worker_shell(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        return None

    def announce_rejected_tracing(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        return None

    def reconcile_scratch(self, runner_id: str) -> None:
        return None

    def announce(self, note: StartupNote) -> None:
        return None


def serving_root(
    host_config: HostConfig, host: HostProcess, compose: RunnerCompose | None = None
) -> HostRoot[FakeWiring, FakeResume]:
    """The production host root over ``host``; closing it closes each runner started on it, then its process scope."""
    return HostRoot[FakeWiring, FakeResume].serving(host, host_config, compose=compose)


def start_on(root: HostRoot[FakeWiring, FakeResume], built: BuiltRunner) -> RunnerProcess:
    """``built`` started on ``root`` as a reconcile starts one — its child opened and its runner composed and placed —
    and never served. Raises :class:`~winter_fleet.runner.hosting.ports.RunnerStartFailed`."""
    start = cast("IRunnerStart[FakeWiring, FakeResume]", _QuietStart())
    live = start_runner(built, start, root.runners).live
    _remember_child(live.runner, live.child)
    return live.runner


def running_host_service(host_config: HostConfig, host: HostProcess, hub: IHostRunnerHub) -> HostedRunnerService:
    """The running ``host``'s runner service as its registration builds it, over the host scope's registered
    collaborators, asking ``hub`` in place of the host's own hub client."""
    resolver = host.infrastructure.resolver
    return composition.running_host_runner_service(
        host_config,
        resolver.get(IWriteHostedRunnerRepository),
        resolver.get(IReadRunnerNames),
        resolver.get(IAdmittedRunners),
        resolver.get(IWriteAdmittedHubToken),
        resolver.get(IHostTransactions),
        resolver.get(HubTokens),
        resolver.get(IClock),
        resolver.get(HostSettingsInForce | None),
        resolver.get(MarkImages),
        hub,
    )


def hosted_runners_asking(monkeypatch: pytest.MonkeyPatch, hub: IHostRunnerHub) -> None:
    """Hosts opened from here on register their runner service over ``hub`` in place of their own hub client: the
    production factory, handed the stand-in as the container builds the service."""
    build = edge_wiring.running_host_runner_service
    signature = inspect.signature(build)

    @functools.wraps(build)
    def over_stand_in(*args: Any, **kwargs: Any) -> HostedRunnerService:
        bound = signature.bind(*args, **kwargs)
        bound.arguments["hub"] = hub
        return build(*bound.args, **bound.kwargs)

    monkeypatch.setattr(edge_wiring, "running_host_runner_service", over_stand_in)


def host_tick_of(
    host: HostProcess, *, interval: Callable[[], float], stepper: HostPassStepper | None = None
) -> PeriodicPassDriver:
    """The host tick thread over ``host``'s scope, driving ``stepper``, else the host's own registered pass."""
    resolver = host.infrastructure.resolver
    return host_tick_driver(
        stepper or resolver.get(HostPassStepper),
        interval=interval,
        wakes=resolver.get(WakeSignals),
        clock=resolver.get(IMonotonicClock),
    )
