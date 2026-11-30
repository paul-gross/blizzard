"""A host graph with its runners already composed over it, for the tests that drive a host's runners — their loops,
stores and settings — without opening the host root a served host composes them under; the same host opened under
the production host root with a child for each runner, for the tests that serve it; and the production host root
over a host, for the tests that start one more runner on it."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any, cast

from sqlalchemy import Engine

from blizzard.foundation.clock import IClock
from blizzard.foundation.logging import get_logger
from blizzard.foundation.trace_export.exporter import ITraceExporter
from blizzard.runner import composition
from blizzard.runner.composition import (
    HostProcess,
    IRunnerStart,
    RunnerChildStores,
    RunnerCompose,
    RunnerHubCollaborators,
    RunnerProcess,
    StartupNote,
    runner_events,
    runner_flags,
    runner_hub_binding,
    runner_hub_token,
    runner_hub_token_source,
    runner_identity_client,
    runner_identity_verdict,
    start_runner,
)
from blizzard.runner.harness.binding_selection import BindingSelection
from blizzard.runner.harness.bundle import BundleSnapshot
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_root import HostRoot, OpenedHost
from blizzard.runner.host_root import open_host as open_production_host
from blizzard.runner.host_settings_reader import HostSettingsInForce
from blizzard.runner.hosting.ports import IHostRunnerHub
from blizzard.runner.hosting.retirement import hub_noticed_retirement
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.hub_version import HubVersionHolder
from blizzard.runner.hub.identity import seeded_runner_identity
from blizzard.runner.hub.internal.http_hub import RunnerIdentityTransport
from blizzard.runner.hub.internal.runner_infrastructure import retired_runner_watch
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.store.errors import RunnerStoreErrorFactory
from blizzard.runner.store.internal.host_external_usage_store import ExternalUsageStore
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.store.wiring import runner_store_bundle
from blizzard.runner.stores import HostStores
from tests.support.host_runner_graph import FakeResume, FakeWiring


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
    """The host ``host`` declares, and each of ``runners`` composed over it under the options a boot would compose it
    with; closing the host closes them. ``host_options`` are :func:`~blizzard.runner.composition.build_host_process`'s."""
    process = composition.build_host_process(host, environ=environ, **host_options)
    compose = _compose(runners, bundles, selections, publish_bundles, environ, trace_exporter)
    try:
        for built in runners:
            process.runners = (*process.runners, _composed(compose, host, process, built))
    except BaseException:
        process.close()
        raise
    return process


def _composed(compose: RunnerCompose, host: HostConfig, process: HostProcess, built: BuiltRunner) -> RunnerProcess:
    """``built`` composed outside a runner child, over stores bound to it as its child would bind them."""
    errors = RunnerStoreErrorFactory(get_logger("blizzard.runner.store"))
    connections = RunnerStoreConnections(process.engine, errors, built.id)
    stores = RunnerChildStores(
        runner_store_bundle(connections, process.clock), connections, ExternalUsageStore(connections)
    )
    return compose.runner(
        host, process, built, stores=stores, hub=hub_collaborators_outside_child(process, built, stores)
    )


def hub_collaborators_outside_child(
    process: HostProcess, built: BuiltRunner, stores: RunnerChildStores
) -> RunnerHubCollaborators:
    """``built``'s hub collaborators built over ``process`` and ``stores`` by the providers its child registers."""
    binding = runner_hub_binding(built)
    rows = stores.stores.identity
    token = runner_hub_token(built, runner_hub_token_source(process.hub_tokens, binding))
    transport = RunnerIdentityTransport(runner_identity_client(built, token, process.platform_tracing))
    retirement = hub_noticed_retirement(binding, process.host_stores.hosted_runners, process.clock, process.retirements)
    return RunnerHubCollaborators(
        identity=seeded_runner_identity(process.readiness, rows),
        identity_verdict=runner_identity_verdict(built),
        retirement=retired_runner_watch(binding, rows, retirement, transport),
        hub_token=token,
        identity_transport=transport,
        events=runner_events(process.events, binding),
        flags=runner_flags(built, process.flag_registry),
        hub_version=HubVersionHolder(),
    )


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
    return open_production_host(process, host, runners, compose=compose)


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

    def resume(self, runner: RunnerProcess) -> FakeResume:
        return FakeResume()

    def reconcile_scratch(self, runner: RunnerProcess) -> None:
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
    and never served. Raises :class:`~blizzard.runner.composition.RunnerStartFailed`."""
    start = cast("IRunnerStart[FakeWiring, FakeResume]", _QuietStart())
    return start_runner(built, start, root.runners).live.runner


def running_host_service(host_config: HostConfig, host: HostProcess, hub: IHostRunnerHub) -> HostedRunnerService:
    """The running ``host``'s runner service as its registration builds it, over the host scope's registered
    collaborators, asking ``hub`` in place of the host's own hub client."""
    resolver = host.infrastructure.resolver
    return composition.running_host_runner_service(
        host_config,
        resolver.get(Engine),
        resolver.get(HostStores),
        resolver.get(HubTokens),
        resolver.get(IClock),
        resolver.get(HostSettingsInForce | None),
        hub,
    )
