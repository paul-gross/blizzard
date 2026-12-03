"""The runner's edge registrations: the providers that read a built runner, its compose options or the host's config,
build a client, a thread pool or harnesses, or join two areas — the host's roster and live runner set, each runner
child's edges, the served app's services, and the factories and absent declarations of the host's runner reconcile."""

from __future__ import annotations

from typing import Any

from blizzard.foundation.clock import IClock, IMonotonicClock
from blizzard.foundation.flags import Flags
from blizzard.foundation.registry.interface import Lifetime, Registry, port, unsupplied
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.runner.api.app_roles import (
    AppHubClient,
    BorrowedRunners,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubProxyClient,
    HubRetryClock,
    ServedRunnerConfig,
)
from blizzard.runner.composition import (
    HostAttachments,
    HostRunnerReconcile,
    HostRunnerRoster,
    HostRunnerSet,
    RunnerCompose,
    app_controlled_clock,
    app_hub_auth_mode,
    app_hub_origin,
    app_jwks_cache,
    app_session_secret,
    app_trusted_proxies,
    borrowed_runner_registry,
    build_host_settings_application,
    federation_settings,
    host_declared_subscriptions,
    host_free_runner_config,
    host_free_runner_events,
    host_free_selftests,
    host_free_sign_in,
    host_maybe_readiness,
    host_readiness,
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
    runner_attempt_records,
    runner_event_publishers,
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
    runner_retirements,
    runner_selftests,
    runner_settings_authoring,
    runner_settings_reader,
    runner_settings_seed,
    runner_takeover,
    runner_trace_settings,
    runner_trace_status,
    runner_transcripts,
    running_host_runner_service,
    served_apply_targets,
    served_hub_proxy_client,
    served_runner_registry,
    served_runner_view,
    served_runners,
    settings_seed_clock,
    system_hub_retry_clock,
)
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.events.broker import EventBroker
from blizzard.runner.host_config import BuiltRunner
from blizzard.runner.host_pass import host_pass_stepper
from blizzard.runner.host_records_live import HostRecordsReconcile
from blizzard.runner.host_seeding import IHostedRunnerSource
from blizzard.runner.host_settings_reader import HostSettingsInForce
from blizzard.runner.hosting.ports import IReadHostedRunnerRepository
from blizzard.runner.hosting.reconcile import RunnerStartFailures
from blizzard.runner.hosting.retirement import RetirementNotices
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.client import ITokenIdentityReader
from blizzard.runner.hub.identity import IIdentityOnContact
from blizzard.runner.hub.sealed_tokens import IWriteHubTokenRepository
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from blizzard.runner.lifecycle.takeover import TakeoverService
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.loop.step_passes import HostPassStepper
from blizzard.runner.loop_wiring import (
    RunnerStepper,
    loop_context_factory,
    open_runner_stepper,
    resume_marking,
    runner_status_service,
)
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.settings.authoring import HostSettingsApplication, RunnerSettingsAuthoring
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.store.runner_bound import RunnerStoreBinding
from blizzard.runner.stores import IHeldSettingsRecords, IRunnerBinding
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService
from blizzard.runner.transcripts.service import TranscriptService


def host_runner_set(roster: HostRunnerRoster) -> HostRunnerSet[Any, Any]:
    """The host's live runner set over its roster — the set the first root attached to the host scope binds."""
    return HostRunnerSet(roster)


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


def register_host_free_stepper(registry: Registry) -> None:
    """Declare the host pass stepper absent, for the host-free graph."""
    registry.factory(unsupplied(HostPassStepper, label=HOST_STEPPER_ABSENT), lifetime=Lifetime.PROCESS)


def register_hosted_runners(registry: Registry, *, store_hosts: bool, registered: bool) -> None:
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
    register_app_edges(registry)
    config = registry.factory(runner_own_config, lifetime=Lifetime.RUNNER)
    registry.optional(port(ServedRunnerConfig), config, lifetime=Lifetime.RUNNER)
    registry.factory(served_hub_proxy_client, lifetime=Lifetime.RUNNER)
    identity = registry.factory(proxy_identity_check, lifetime=Lifetime.RUNNER)
    registry.optional(port(IIdentityOnContact), identity, lifetime=Lifetime.RUNNER)
    token_identity = registry.factory(proxy_token_identity, lifetime=Lifetime.RUNNER)
    registry.optional(port(ITokenIdentityReader), token_identity, lifetime=Lifetime.RUNNER)
    register_runner_app_edges(registry)


def register_host_settings_application(registry: Registry, *, settings_in_force: bool) -> None:
    """Declare the host settings document's apply and export over the host's records and served runners — ``None``
    on a host that serves no settings."""
    key = port(HostSettingsApplication)
    if settings_in_force:
        targets = registry.factory(served_apply_targets, lifetime=Lifetime.PROCESS)
        registry.alias(port(IHeldSettingsRecords), targets)
        application = registry.factory(build_host_settings_application, lifetime=Lifetime.PROCESS)
        registry.optional(key, application, lifetime=Lifetime.PROCESS)
    else:
        registry.optional(key, None, lifetime=Lifetime.PROCESS)


def register_host_free_app(registry: Registry) -> None:
    """The app edges over what an app built without a host root is handed as scope context, and the runner child it
    opens for each runner it serves over that runner's :class:`BuiltRunner`: its config, hub forwards, event
    publisher and self-test service, and every service only a host builds ``None`` or absent — a test root replaces
    whichever it substitutes."""
    registry.context(port(RunnerConfig), lifetime=Lifetime.PROCESS)
    registry.context(port(IClock), lifetime=Lifetime.PROCESS)
    registry.context(port(IMonotonicClock), lifetime=Lifetime.PROCESS)
    registry.context(port(Flags), lifetime=Lifetime.PROCESS)
    registry.context(port(BorrowedRunners), lifetime=Lifetime.PROCESS)
    registry.factory(borrowed_runner_registry, lifetime=Lifetime.PROCESS)
    registry.factory(served_runners, lifetime=Lifetime.PROCESS)
    registry.context(port(AppHubClient), lifetime=Lifetime.PROCESS)
    registry.context(port(HubRetryClock), lifetime=Lifetime.PROCESS)
    registry.context(port(HubProxyClient), lifetime=Lifetime.PROCESS)
    registry.context(port(HostServedWorkspaces), lifetime=Lifetime.PROCESS)
    registry.context(port(HostDeclaredSubscriptions), lifetime=Lifetime.PROCESS)
    registry.factory(host_free_sign_in, lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(ReadinessService | None), lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(EventBroker | None), lifetime=Lifetime.PROCESS)
    registry.optional(port(HostedRunnerService), None, lifetime=Lifetime.PROCESS)
    registry.optional(port(RunnerStartFailures), None, lifetime=Lifetime.PROCESS)
    register_app_edges(registry)
    registry.context(port(BuiltRunner), lifetime=Lifetime.RUNNER)
    config = registry.factory(host_free_runner_config, lifetime=Lifetime.RUNNER)
    registry.optional(port(ServedRunnerConfig), config, lifetime=Lifetime.RUNNER)
    registry.factory(served_hub_proxy_client, lifetime=Lifetime.RUNNER)
    registry.factory(host_free_runner_events, lifetime=Lifetime.RUNNER)
    registry.factory(host_free_selftests, lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(RunnerSettingsReader | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(RunnerSettingsAuthoring | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(RunnerStepper | None), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(LocalLeaseService, label="lease service"), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(TranscriptService, label="transcript service"), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(AttachmentService, label="attachment service"), lifetime=Lifetime.RUNNER)
    registry.factory(
        unsupplied(GitCommitDeclarationService, label="git-commit declaration service"), lifetime=Lifetime.RUNNER
    )
    registry.factory(unsupplied(TakeoverService, label="takeover service"), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(RequeueService, label="requeue service"), lifetime=Lifetime.RUNNER)
    register_host_settings_application(registry, settings_in_force=False)
    register_runner_app_edges(registry)


def register_host_free_unbound(registry: Registry) -> None:
    """Declare each runner child's store binding ``None`` on a host-free graph handed no engine."""
    registry.factory(unsupplied(IRunnerBinding | None), lifetime=Lifetime.RUNNER)


def register_host_free_stores(registry: Registry) -> None:
    """The store edges of a host-free graph handed an engine: the clock the settings it seeds are stamped by, each
    runner child's binding from its :class:`BuiltRunner`, and its floor clears over its usage limits."""
    registry.factory(settings_seed_clock, lifetime=Lifetime.PROCESS)
    registry.factory(runner_store_binding, lifetime=Lifetime.RUNNER)
    floor_clears = registry.factory(runner_floor_clears, lifetime=Lifetime.RUNNER)
    registry.optional(port(RunnerFloorClearService), floor_clears, lifetime=Lifetime.RUNNER)


def register_runner_app_edges(registry: Registry) -> None:
    """The runner-lifetime services each runner child an app serves holds over that runner's own config, hub proxy
    client, identity collaborators, status service and environments' reads: its hub forward channels, and the view a
    host read takes of it."""
    registry.factory(hub_proxies, lifetime=Lifetime.RUNNER)
    registry.factory(served_runner_view, lifetime=Lifetime.RUNNER)


def runner_store_binding(built: BuiltRunner) -> RunnerStoreBinding:
    """The runner a child's stores are bound to: its hosted row's id, never the host file's."""
    return RunnerStoreBinding(built.id)


def register_runner_edges(registry: Registry) -> None:
    """Each runner child's collaborators built from its :class:`BuiltRunner`, its compose options and the host's
    inputs: the binding its hub areas answer for, its identity verdict, held token, identity client, flags and events;
    its spawner, tracing settings, replay tracing source, harness assembly, sets and key; its settings reader and seed;
    its loop-context factory, restart-resume hooks and stepper; and its roster entry."""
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
    registry.factory(resume_marking, lifetime=Lifetime.RUNNER)
    stepper = registry.resource(open_runner_stepper, lifetime=Lifetime.RUNNER)
    registry.optional(port(RunnerStepper), stepper, lifetime=Lifetime.RUNNER)
    registry.factory(runner_process, lifetime=Lifetime.RUNNER)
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


def register_runner_children(registry: Registry) -> None:
    """The host's root attachments, its roster — borrowed as the scope opens — its live runner set, the accessors
    reaching each runner's retirement watch, attempt handle and event publisher through it, and readiness over it, and
    each runner child's context, store binding, stores and edges."""
    registry.service(HostAttachments, lifetime=Lifetime.PROCESS)
    registry.context(port(HostRunnerRoster), lifetime=Lifetime.PROCESS)
    registry.factory(host_runner_set, lifetime=Lifetime.PROCESS)
    registry.factory(runner_retirements, lifetime=Lifetime.PROCESS)
    registry.factory(runner_attempt_records, lifetime=Lifetime.PROCESS)
    registry.factory(runner_event_publishers, lifetime=Lifetime.PROCESS)
    registry.factory(host_readiness, lifetime=Lifetime.PROCESS)
    registry.context(port(BuiltRunner), lifetime=Lifetime.RUNNER)
    registry.context(port(RunnerCompose), lifetime=Lifetime.RUNNER)
    registry.factory(settings_seed_clock, lifetime=Lifetime.PROCESS)
    registry.factory(runner_store_binding, lifetime=Lifetime.RUNNER)
    register_runner_edges(registry)
