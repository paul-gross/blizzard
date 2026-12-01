"""Host registrations over what the legacy composer still owns: its named leaves, and the factories and
absent declarations for objects it still builds."""

from __future__ import annotations

import threading
from datetime import tzinfo
from typing import Any, cast

from blizzard.foundation.clock import IClock, IMonotonicClock
from blizzard.foundation.flags import FlagRegistry, Flags
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.runner.api.app_roles import (
    AppHubClient,
    BorrowedRunner,
    BorrowedRunners,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubRetryClock,
    ServedRunnerConfig,
)
from blizzard.runner.composition import (
    HostProcess,
    HostRunnerReconcile,
    HostRunnerSet,
    RunnerCompose,
    app_controlled_clock,
    app_hub_auth_mode,
    app_hub_origin,
    app_jwks_cache,
    app_session_secret,
    app_trusted_proxies,
    borrowed_environments,
    borrowed_external_usage,
    borrowed_harness_health,
    borrowed_host_identity,
    borrowed_host_invariants,
    borrowed_host_registration,
    borrowed_hub_proxy_client,
    borrowed_hub_token,
    borrowed_identity_check,
    borrowed_identity_verdict,
    borrowed_known_harnesses,
    borrowed_maybe_ask_reads,
    borrowed_maybe_external_usage,
    borrowed_maybe_graph_artifacts,
    borrowed_maybe_hosted_runners,
    borrowed_maybe_lane,
    borrowed_maybe_runner_config,
    borrowed_maybe_subscription_records,
    borrowed_maybe_workspace_records,
    borrowed_required_environments,
    borrowed_required_runner_status,
    borrowed_runner_ask_reads,
    borrowed_runner_asks,
    borrowed_runner_attachment_reads,
    borrowed_runner_attachments,
    borrowed_runner_binding,
    borrowed_runner_config,
    borrowed_runner_escalation_reads,
    borrowed_runner_flags,
    borrowed_runner_floor_clears,
    borrowed_runner_git_commits,
    borrowed_runner_identity,
    borrowed_runner_lease_liveness,
    borrowed_runner_lease_record,
    borrowed_runner_lease_sessions,
    borrowed_runner_leases,
    borrowed_runner_outbound_reads,
    borrowed_runner_pause,
    borrowed_runner_registry,
    borrowed_runner_requeue,
    borrowed_runner_requeue_reads,
    borrowed_runner_selftests,
    borrowed_runner_settings_authoring,
    borrowed_runner_settings_reader,
    borrowed_runner_status,
    borrowed_runner_takeover,
    borrowed_runner_takeover_reads,
    borrowed_runner_tokens,
    borrowed_runner_trace_replay,
    borrowed_runner_trace_status,
    borrowed_runner_transcripts,
    borrowed_runner_usage,
    borrowed_self_test_harnesses,
    borrowed_sign_in,
    borrowed_subscription_records,
    borrowed_telemetry_receiver,
    borrowed_token_identity,
    borrowed_workspace_records,
    build_host_settings_application,
    federation_settings,
    host_declared_subscriptions,
    host_maybe_external_usage,
    host_maybe_hosted_runners,
    host_maybe_hub_tokens,
    host_maybe_lane,
    host_maybe_readiness,
    host_maybe_subscription_records,
    host_maybe_workspace_records,
    host_served_workspaces,
    host_sign_in,
    hub_proxies,
    open_app_hub_client,
    open_archived_transcript_client,
    open_hub_proxy_client,
    open_runner_harness_sets,
    open_runner_identity_transport,
    open_spawner_executor,
    proxy_identity_check,
    proxy_token_identity,
    runner_apply_target,
    runner_attachments,
    runner_child_stores,
    runner_current_hub_token,
    runner_events,
    runner_flags,
    runner_floor_clears,
    runner_git_commit_declarations,
    runner_harness_assembly,
    runner_harness_key,
    runner_hub_binding,
    runner_hub_token,
    runner_identity_verdict,
    runner_lease_service,
    runner_own_config,
    runner_process,
    runner_replay_tracing,
    runner_requeue,
    runner_selftests,
    runner_settings_authoring,
    runner_settings_reader,
    runner_settings_seed,
    runner_takeover,
    runner_trace_settings,
    runner_trace_status,
    runner_transcripts,
    running_host_runner_service,
    served_ask_reads,
    served_asks,
    served_environments,
    served_graph_artifacts,
    served_hub_proxy_client,
    served_identity_verdict,
    served_lease_liveness,
    served_lease_sessions,
    served_runner_registry,
    served_runner_status,
    served_runner_view,
    served_runners,
    settings_seed_clock,
    system_hub_retry_clock,
)
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.environments.workspaces import HostWorkspaces
from blizzard.runner.events.broker import EventBroker
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_pass import host_pass_stepper
from blizzard.runner.host_records_live import HostRecordsReconcile
from blizzard.runner.host_seeding import IHostedRunnerSource
from blizzard.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from blizzard.runner.hosting.ports import IReadHostedRunnerRepository, IWriteHostedRunnerRepository
from blizzard.runner.hosting.reconcile import RunnerStartFailures
from blizzard.runner.hosting.retirement import RetirementNotices
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.client import ITokenIdentityReader
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.host_identity import ICurrentHostIdentity
from blizzard.runner.hub.host_registration import HostRegistrationHolder, ICurrentHostRegistration
from blizzard.runner.hub.identity import ICurrentRunnerIdentity, IIdentityOnContact
from blizzard.runner.hub.sealed_tokens import HubTokens, IWriteHubTokenRepository
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.loop.step_passes import HostPassStepper
from blizzard.runner.loop_wiring import (
    RunnerStepper,
    borrowed_runner_stepper,
    loop_context_factory,
    open_runner_stepper,
    runner_status_service,
)
from blizzard.runner.process.child_env import ToolProfileHolder
from blizzard.runner.process.child_processes import IChildProcesses
from blizzard.runner.settings.authoring import HostSettingsApplication
from blizzard.runner.status.invariants import HostInvariantCheck
from blizzard.runner.store import host_resources
from blizzard.runner.store.runner_bound import RunnerStoreBinding
from blizzard.runner.stores import HostReadStores, HostStores
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService
from blizzard.runner.throttle.usage_limits import IWriteSubscriptionUsageLimitRepository
from blizzard.runner.tracing.receiving import TelemetryReceiver


class LegacyHostRef:
    """The legacy runner assembler's host, attached after host infrastructure opens."""

    def __init__(self) -> None:
        self.host: HostProcess | None = None
        self.roots_lock = threading.RLock()
        self.roots: Any = None

    def attach(self, host: HostProcess) -> None:
        if self.host is host:
            return
        if self.host is not None:
            raise RuntimeError("the legacy host is already attached")
        self.host = host


def legacy_host(reference: LegacyHostRef) -> HostProcess:
    assert reference.host is not None
    return reference.host


def legacy_runner_set(host: HostProcess) -> HostRunnerSet[Any, Any]:
    return HostRunnerSet(host)


#: What answers a resolution of the runner reconcile on a host that starts no runner from its store.
HOST_RUNNER_RECONCILE_ABSENT = "host runner reconcile"
#: What answers a resolution of the running host's runner service on a host with no hub client of its own.
HOSTED_RUNNER_SERVICE_ABSENT = "hosted runner service"


def runner_reconcile(
    roster: IReadHostedRunnerRepository,
    tokens: IWriteHubTokenRepository,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    runners: HostRunnerSet[Any, Any],
    source: IHostedRunnerSource,
    failures: RunnerStartFailures,
) -> HostRunnerReconcile[Any, Any]:
    return HostRunnerReconcile(roster, tokens, tick_in_force, runners, source, failures)


def reconciled_start_failures(reconcile: HostRunnerReconcile[Any, Any] | None) -> RunnerStartFailures | None:
    """The runners whose latest start failed — ``None`` on a host whose tick starts no runner."""
    return reconcile.failures if reconcile is not None else None


def registered_host_pass_stepper(
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    clock: IClock,
    settings: HostSettingsInForce | None,
    records: HostRecordsReconcile | None,
    retirements: RetirementNotices,
    reconcile: HostRunnerReconcile[Any, Any] | None,
) -> HostPassStepper:
    return host_pass_stepper(
        tick_in_force,
        clock=clock,
        settings=settings,
        records=records,
        retirements=retirements,
        reconcile=reconcile.run if reconcile is not None else None,
    )


#: What answers a resolution of the host pass stepper on an app built without one.
HOST_STEPPER_ABSENT = "host stepper"


def register_borrowed_host_stepper(registry: Registry, *, handed: bool) -> None:
    """Declare the host pass stepper an app built without a host root is handed, else absent."""
    if handed:
        registry.context(port(HostPassStepper), lifetime=Lifetime.PROCESS)
    else:
        registry.absent(port(HostPassStepper), lifetime=Lifetime.PROCESS, label=HOST_STEPPER_ABSENT)


def register_hosted_runners(registry: LegacyRegistry, *, store_hosts: bool, registered: bool) -> None:
    """Declare the reconcile of the host's live runners against its
    hosted ones — absent unless ``store_hosts`` — the running host's runner service — absent unless ``registered``,
    which gives the host a hub client — and the host pass stepping both reconciles."""
    if store_hosts:
        reconcile = registry.factory(runner_reconcile, lifetime=Lifetime.PROCESS)
        registry.optional(port(HostRunnerReconcile[Any, Any]), reconcile, lifetime=Lifetime.PROCESS)
    else:
        registry.absent(
            port(HostRunnerReconcile[Any, Any]), lifetime=Lifetime.PROCESS, label=HOST_RUNNER_RECONCILE_ABSENT
        )
        registry.optional(port(HostRunnerReconcile[Any, Any]), None, lifetime=Lifetime.PROCESS)
    if registered:
        service = registry.factory(running_host_runner_service, lifetime=Lifetime.PROCESS)
        registry.optional(port(HostedRunnerService), service, lifetime=Lifetime.PROCESS)
    else:
        registry.absent(port(HostedRunnerService), lifetime=Lifetime.PROCESS, label=HOSTED_RUNNER_SERVICE_ABSENT)
        registry.optional(port(HostedRunnerService), None, lifetime=Lifetime.PROCESS)
    registry.factory(reconciled_start_failures, lifetime=Lifetime.PROCESS)
    registry.factory(registered_host_pass_stepper, lifetime=Lifetime.PROCESS)


def register_app_edges(registry: Registry) -> None:
    """The app-level services every graph an app serves from derives from its config, clock, hub client and sign-in
    client: the hub auth mode, JWKS cache, trusted proxies, hub origin, session secret, federation settings and
    controlled clock."""
    registry.factory(app_hub_auth_mode, lifetime=Lifetime.PROCESS)
    registry.factory(app_jwks_cache, lifetime=Lifetime.PROCESS)
    registry.factory(app_trusted_proxies, lifetime=Lifetime.PROCESS)
    registry.factory(app_hub_origin, lifetime=Lifetime.PROCESS)
    registry.factory(app_session_secret, lifetime=Lifetime.PROCESS)
    registry.factory(federation_settings, lifetime=Lifetime.PROCESS)
    registry.factory(app_controlled_clock, lifetime=Lifetime.PROCESS)


def register_host_app(registry: Registry) -> None:
    """The served app's services over the host's own keys, at process lifetime for its host routes and at runner
    lifetime for each runner child; a ``maybe`` read is ``None`` on a host without what it reads, so its routes
    degrade rather than the graph refusing."""
    registry.resource(open_app_hub_client, lifetime=Lifetime.PROCESS)
    registry.factory(system_hub_retry_clock, lifetime=Lifetime.PROCESS)
    registry.factory(served_runner_registry, lifetime=Lifetime.PROCESS)
    registry.factory(served_runners, lifetime=Lifetime.PROCESS)
    registry.factory(host_sign_in, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_readiness, lifetime=Lifetime.PROCESS)
    registry.factory(host_served_workspaces, lifetime=Lifetime.PROCESS)
    registry.factory(host_declared_subscriptions, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_hub_tokens, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_lane, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_workspace_records, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_subscription_records, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_external_usage, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_hosted_runners, lifetime=Lifetime.PROCESS)
    registry.factory(served_graph_artifacts, lifetime=Lifetime.PROCESS)
    register_app_edges(registry)
    config = registry.factory(runner_own_config, lifetime=Lifetime.RUNNER)
    registry.optional(port(ServedRunnerConfig), config, lifetime=Lifetime.RUNNER)
    registry.factory(served_hub_proxy_client, lifetime=Lifetime.RUNNER)
    identity = registry.factory(proxy_identity_check, lifetime=Lifetime.RUNNER)
    registry.optional(port(IIdentityOnContact), identity, lifetime=Lifetime.RUNNER)
    token_identity = registry.factory(proxy_token_identity, lifetime=Lifetime.RUNNER)
    registry.optional(port(ITokenIdentityReader), token_identity, lifetime=Lifetime.RUNNER)
    token = registry.factory(runner_current_hub_token, lifetime=Lifetime.RUNNER)
    registry.optional(port(ICurrentHubToken), token, lifetime=Lifetime.RUNNER)
    registry.factory(served_identity_verdict, lifetime=Lifetime.RUNNER)
    registry.factory(served_runner_status, lifetime=Lifetime.RUNNER)
    registry.factory(served_environments, lifetime=Lifetime.RUNNER)
    registry.factory(served_asks, lifetime=Lifetime.RUNNER)
    registry.factory(served_lease_liveness, lifetime=Lifetime.RUNNER)
    registry.factory(served_lease_sessions, lifetime=Lifetime.RUNNER)
    registry.factory(served_ask_reads, lifetime=Lifetime.RUNNER)
    register_runner_app_edges(registry)


def register_host_settings_application(registry: Registry, *, settings_in_force: bool) -> None:
    """Declare the host settings document's apply and export over the host's records and served runners — ``None``
    on a host that serves no settings."""
    key = port(HostSettingsApplication)
    if settings_in_force:
        application = registry.factory(build_host_settings_application, lifetime=Lifetime.PROCESS)
        registry.optional(key, application, lifetime=Lifetime.PROCESS)
    else:
        registry.optional(key, None, lifetime=Lifetime.PROCESS)


def register_borrowed_app(registry: Registry) -> None:
    """The app edges over what an app built without a host root is handed as scope context, and the runner child it
    opens for each runner it serves over that runner's lent seams; a read it is handed none of resolves ``None``."""
    registry.context(port(RunnerConfig), lifetime=Lifetime.PROCESS)
    registry.context(port(IClock), lifetime=Lifetime.PROCESS)
    registry.context(port(Flags), lifetime=Lifetime.PROCESS)
    registry.context(port(BorrowedRunners), lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_runner_registry, lifetime=Lifetime.PROCESS)
    registry.factory(served_runners, lifetime=Lifetime.PROCESS)
    registry.context(port(AppHubClient), lifetime=Lifetime.PROCESS)
    registry.context(port(HubRetryClock), lifetime=Lifetime.PROCESS)
    registry.context(
        port(cast("type[ICurrentRunnerIdentity | None]", ICurrentRunnerIdentity | None)), lifetime=Lifetime.PROCESS
    )
    registry.context(
        port(cast("type[ICurrentHostRegistration | None]", ICurrentHostRegistration | None)), lifetime=Lifetime.PROCESS
    )
    registry.context(
        port(cast("type[ICurrentHostIdentity | None]", ICurrentHostIdentity | None)), lifetime=Lifetime.PROCESS
    )
    registry.factory(borrowed_sign_in, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_host_identity, lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[ReadinessService | None]", ReadinessService | None)), lifetime=Lifetime.PROCESS)
    registry.context(
        port(cast("type[HostInvariantCheck | None]", HostInvariantCheck | None)), lifetime=Lifetime.PROCESS
    )
    registry.factory(borrowed_host_invariants, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_host_registration, lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[EventBroker | None]", EventBroker | None)), lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[TelemetryReceiver | None]", TelemetryReceiver | None)), lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_telemetry_receiver, lifetime=Lifetime.PROCESS)
    registry.context(port(HostServedWorkspaces), lifetime=Lifetime.PROCESS)
    registry.context(port(HostDeclaredSubscriptions), lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[HubTokens | None]", HubTokens | None)), lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[HostReadStores | None]", HostReadStores | None)), lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_workspace_records, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_subscription_records, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_external_usage, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_lane, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_workspace_records, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_subscription_records, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_external_usage, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_hosted_runners, lifetime=Lifetime.PROCESS)
    registry.optional(port(HostedRunnerService), None, lifetime=Lifetime.PROCESS)
    registry.optional(port(RunnerStartFailures), None, lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_maybe_graph_artifacts, lifetime=Lifetime.PROCESS)
    register_app_edges(registry)
    registry.context(port(BorrowedRunner), lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_usage, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_binding, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_settings_reader, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_settings_authoring, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_stepper, lifetime=Lifetime.RUNNER)
    register_host_settings_application(registry, settings_in_force=False)
    registry.factory(borrowed_runner_config, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_maybe_runner_config, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_hub_proxy_client, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_identity_check, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_token_identity, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_hub_token, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_identity_verdict, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_status, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_environments, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_leases, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_transcripts, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_attachments, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_git_commits, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_asks, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_lease_liveness, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_lease_sessions, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_identity, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_required_runner_status, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_required_environments, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_tokens, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_lease_record, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_takeover_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_attachment_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_maybe_ask_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_trace_status, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_trace_replay, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_ask_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_requeue_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_escalation_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_outbound_reads, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_pause, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_floor_clears, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_takeover, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_requeue, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_selftests, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_known_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_self_test_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_harness_health, lifetime=Lifetime.RUNNER)
    registry.factory(borrowed_runner_flags, lifetime=Lifetime.RUNNER)
    register_runner_app_edges(registry)


def register_runner_app_edges(registry: Registry) -> None:
    """The runner-lifetime services each runner child an app serves holds over that runner's own config, hub proxy
    client, identity collaborators, status service and environments' reads: its hub forward channels, and the view a
    host read takes of it."""
    registry.factory(hub_proxies, lifetime=Lifetime.RUNNER)
    registry.factory(served_runner_view, lifetime=Lifetime.RUNNER)


def runner_store_binding(built: BuiltRunner) -> RunnerStoreBinding:
    """The runner a child's stores are bound to: its hosted row's id, never the host file's."""
    return RunnerStoreBinding(built.id)


def register_runner_edges(registry: LegacyRegistry) -> None:
    """Each runner child's collaborators built from its :class:`BuiltRunner`, its compose options and the host's
    inputs: the binding its hub areas answer for, its identity verdict, held token, identity client, flags and events;
    its spawner, tracing settings, replay tracing source, harness assembly, sets and key; its settings reader and seed;
    its loop-context factory and stepper; and the runner assembled from them."""
    registry.factory(runner_hub_binding, lifetime=Lifetime.RUNNER)
    registry.factory(runner_identity_verdict, lifetime=Lifetime.RUNNER)
    registry.factory(runner_hub_token, lifetime=Lifetime.RUNNER)
    registry.resource(open_runner_identity_transport, lifetime=Lifetime.RUNNER)
    registry.factory(runner_flags, lifetime=Lifetime.RUNNER)
    registry.factory(runner_events, lifetime=Lifetime.RUNNER)
    registry.resource(open_spawner_executor, lifetime=Lifetime.RUNNER)
    registry.factory(runner_trace_settings, lifetime=Lifetime.RUNNER)
    registry.factory(runner_replay_tracing, lifetime=Lifetime.RUNNER)
    registry.factory(runner_harness_assembly, lifetime=Lifetime.RUNNER)
    registry.resource(open_runner_harness_sets, lifetime=Lifetime.RUNNER)
    registry.factory(runner_harness_key, lifetime=Lifetime.RUNNER)
    registry.factory(runner_settings_reader, lifetime=Lifetime.RUNNER)
    registry.factory(runner_settings_seed, lifetime=Lifetime.RUNNER)
    registry.factory(loop_context_factory, lifetime=Lifetime.RUNNER)
    stepper = registry.resource(open_runner_stepper, lifetime=Lifetime.RUNNER)
    registry.optional(port(RunnerStepper), stepper, lifetime=Lifetime.RUNNER)
    registry.leaf(runner_process, lifetime=Lifetime.RUNNER)
    register_runner_route_edges(registry)


def register_runner_route_edges(registry: Registry) -> None:
    """The services each runner's routes are served over: its two authenticated hub clients; its lease, transcript,
    status, takeover, requeue, attachment, commit-declaration, trace-status, settings-authoring, floor-clear and
    selftest services."""
    registry.resource(open_archived_transcript_client, lifetime=Lifetime.RUNNER)
    registry.resource(open_hub_proxy_client, lifetime=Lifetime.RUNNER)
    registry.factory(runner_lease_service, lifetime=Lifetime.RUNNER)
    registry.factory(runner_transcripts, lifetime=Lifetime.RUNNER)
    registry.factory(runner_status_service, lifetime=Lifetime.RUNNER)
    registry.factory(runner_takeover, lifetime=Lifetime.RUNNER)
    registry.factory(runner_requeue, lifetime=Lifetime.RUNNER)
    registry.factory(runner_attachments, lifetime=Lifetime.RUNNER)
    registry.factory(runner_git_commit_declarations, lifetime=Lifetime.RUNNER)
    registry.factory(runner_trace_status, lifetime=Lifetime.RUNNER)
    registry.factory(runner_settings_authoring, lifetime=Lifetime.RUNNER)
    registry.factory(runner_apply_target, lifetime=Lifetime.RUNNER)
    floor_clears = registry.factory(runner_floor_clears, lifetime=Lifetime.RUNNER)
    registry.optional(port(RunnerFloorClearService), floor_clears, lifetime=Lifetime.RUNNER)
    registry.factory(runner_selftests, lifetime=Lifetime.RUNNER)


def register_runner_children(registry: LegacyRegistry) -> None:
    registry.service(LegacyHostRef, lifetime=Lifetime.PROCESS)
    registry.leaf(legacy_host, lifetime=Lifetime.PROCESS)
    registry.leaf(legacy_runner_set, lifetime=Lifetime.PROCESS)
    registry.context(port(BuiltRunner), lifetime=Lifetime.RUNNER)
    registry.context(port(RunnerCompose), lifetime=Lifetime.RUNNER)
    registry.factory(settings_seed_clock, lifetime=Lifetime.PROCESS)
    registry.factory(runner_store_binding, lifetime=Lifetime.RUNNER)
    registry.factory(runner_child_stores, lifetime=Lifetime.RUNNER)
    register_runner_edges(registry)


def register_legacy_host(registry: LegacyRegistry) -> Ref[IWriteSubscriptionUsageLimitRepository]:
    """The not-yet-adopted runner assembly over a borrowed host."""
    registry.context(port(HostProcess), lifetime=Lifetime.PROCESS)
    registry.context(port(HostConfig), lifetime=Lifetime.PROCESS)
    registry.context(port(RunnerCompose), lifetime=Lifetime.PROCESS)
    registry.service(HostRunnerSet, lifetime=Lifetime.PROCESS)
    registry.context(port(BuiltRunner), lifetime=Lifetime.RUNNER)
    registry.factory(runner_store_binding, lifetime=Lifetime.RUNNER)
    host_resources.register_borrowed_engine(registry)
    registry.factory(settings_seed_clock, lifetime=Lifetime.PROCESS)
    registry.factory(runner_child_stores, lifetime=Lifetime.RUNNER)
    register_runner_edges(registry)
    usage_limits = registry.context(port(IWriteSubscriptionUsageLimitRepository), lifetime=Lifetime.PROCESS)
    registry.context(port(IClock), lifetime=Lifetime.PROCESS)
    registry.context(port(HostStores), lifetime=Lifetime.PROCESS)
    registry.context(port(tzinfo), lifetime=Lifetime.PROCESS)
    registry.context(port(HostRegistrationHolder), lifetime=Lifetime.PROCESS)
    registry.context(port(ReadinessService), lifetime=Lifetime.PROCESS)
    registry.context(port(HubTokens), lifetime=Lifetime.PROCESS)
    registry.context(port(FlagRegistry), lifetime=Lifetime.PROCESS)
    registry.context(port(cast("type[EventBroker | None]", EventBroker | None)), lifetime=Lifetime.PROCESS)
    registry.context(port(IPlatformTracing), lifetime=Lifetime.PROCESS)
    registry.context(port(RetirementNotices), lifetime=Lifetime.PROCESS)
    registry.context(port(IWriteHostedRunnerRepository), lifetime=Lifetime.PROCESS)
    registry.context(port(IChildProcesses), lifetime=Lifetime.PROCESS)
    registry.context(port(IMonotonicClock), lifetime=Lifetime.PROCESS)
    registry.context(port(HostWorkspaces), lifetime=Lifetime.PROCESS)
    registry.context(port(HostTickInForce[SubscriptionDeclaration]), lifetime=Lifetime.PROCESS)
    registry.context(port(TelemetryReceiver), lifetime=Lifetime.PROCESS)
    registry.context(port(ToolProfileHolder), lifetime=Lifetime.PROCESS)
    registry.context(port(HostSettingsReader), lifetime=Lifetime.PROCESS)
    registry.context(
        port(cast("type[HostSettingsInForce | None]", HostSettingsInForce | None)), lifetime=Lifetime.PROCESS
    )
    return usage_limits
