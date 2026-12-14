"""Runner store registrations over borrowed connections and clock: the host's adapters, and each runner's bound ones."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Engine

from blizzard.foundation.clock import IClock
from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.foundation.roles import adapter_model
from blizzard.runner.process.probe import IProcessProbe
from blizzard.runner.store import store_files
from blizzard.runner.store.errors import RunnerStoreErrorFactory
from blizzard.runner.store.internal.ask_store import AskStore
from blizzard.runner.store.internal.attachment_store import AttachmentStore
from blizzard.runner.store.internal.binding_recovery_store import BindingRecoveryStore
from blizzard.runner.store.internal.check_store import CheckStore
from blizzard.runner.store.internal.elicitation_store import ElicitationStore
from blizzard.runner.store.internal.environment_store import EnvironmentStore
from blizzard.runner.store.internal.escalation_store import EscalationStore
from blizzard.runner.store.internal.execution_observation_store import ExecutionObservationStore
from blizzard.runner.store.internal.git_commit_declaration_store import GitCommitDeclarationStore
from blizzard.runner.store.internal.host_daemon_liveness_store import DaemonLivenessStore
from blizzard.runner.store.internal.host_external_usage_store import ExternalUsageStore, RunnerBoundExternalUsageStore
from blizzard.runner.store.internal.host_graph_artifact_store import GraphArtifactStore
from blizzard.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from blizzard.runner.store.internal.host_hub_token_store import HostHubTokenStore
from blizzard.runner.store.internal.host_identity_store import HostIdentityStore
from blizzard.runner.store.internal.host_infrastructure import connections as unbound_connections
from blizzard.runner.store.internal.host_infrastructure import open_engine, status_reader, store_errors
from blizzard.runner.store.internal.host_ingest_store import HostIngestStore
from blizzard.runner.store.internal.host_jti_cache_store import JtiCacheRepository
from blizzard.runner.store.internal.host_lane_store import HostLaneStore
from blizzard.runner.store.internal.host_lock_store import HostLockStore
from blizzard.runner.store.internal.host_pass_snapshot_store import HostPassSnapshotStore
from blizzard.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from blizzard.runner.store.internal.host_runner_audit import RunnerAudit
from blizzard.runner.store.internal.host_settings_apply_store import HostSettingsApplyStore
from blizzard.runner.store.internal.host_settings_store import HostSettingsStore
from blizzard.runner.store.internal.host_usage_limit_store import SubscriptionUsageLimitStore
from blizzard.runner.store.internal.host_workspace_prompt_store import WorkspacePromptStore
from blizzard.runner.store.internal.identity_store import RunnerIdentityStore
from blizzard.runner.store.internal.invariants import RunnerInvariants
from blizzard.runner.store.internal.invocation_boundary_store import InvocationBoundaryStore
from blizzard.runner.store.internal.lease_liveness_store import LeaseLivenessStore
from blizzard.runner.store.internal.lease_record_store import LeaseRecordStore
from blizzard.runner.store.internal.lease_resume_intent_store import LeaseResumeIntentStore
from blizzard.runner.store.internal.lease_session_store import LeaseSessionStore
from blizzard.runner.store.internal.lease_trace_facts_store import LeaseTraceFactsStore
from blizzard.runner.store.internal.outbound_store import OutboundStore
from blizzard.runner.store.internal.overload_store import OverloadStore
from blizzard.runner.store.internal.pause_store import PauseStore
from blizzard.runner.store.internal.projects_answer_store import ServedProjectsStore
from blizzard.runner.store.internal.requeue_store import RequeueStore
from blizzard.runner.store.internal.runner_admission_store import RunnerAdmissionStore
from blizzard.runner.store.internal.runner_transfer_store import RunnerRowRemovalStore, RunnerTransferStore
from blizzard.runner.store.internal.selftest_result_store import SelfTestResultStore
from blizzard.runner.store.internal.settings_store import RunnerSettingsStore
from blizzard.runner.store.internal.takeover_store import TakeoverStore
from blizzard.runner.store.internal.token_store import TokenStore
from blizzard.runner.store.internal.transactions import (
    RunnerBoundTransactions,
    RunnerOfflineUnits,
    RunnerTransactions,
)
from blizzard.runner.store.internal.transcript_ledger_store import TranscriptLedgerStore
from blizzard.runner.store.internal.usage_limit_store import RunnerUsageLimitStore
from blizzard.runner.store.internal.usage_store import UsageStore
from blizzard.runner.store.runner_bound import (
    RunnerAdmissions,
    RunnerBoundConnections,
    RunnerLeaseRecords,
    RunnerSettingsAdapters,
    RunnerStoreBinding,
)
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.stores import (
    HostStores,
    IHeldSettingsRecords,
    IRunnerAudit,
    IRunnerBinding,
    RunnerStores,
)
from blizzard.runner.transactions import IHostTransactions


def register_host_infrastructure(registry: Registry) -> None:
    """Declare the host's engine, closed with the process, and its store errors, unbound connections and status
    reader."""
    registry.resource(open_engine, lifetime=Lifetime.PROCESS)
    registry.factory(store_errors, lifetime=Lifetime.PROCESS)
    registry.factory(unbound_connections, lifetime=Lifetime.PROCESS)
    registry.factory(status_reader, lifetime=Lifetime.PROCESS)


def register_handed_engine(registry: Registry) -> None:
    """The host's connections and store errors over the engine its opener hands it."""
    registry.context(port(Engine), lifetime=Lifetime.PROCESS)
    registry.factory(store_errors, lifetime=Lifetime.PROCESS)
    registry.factory(unbound_connections, lifetime=Lifetime.PROCESS)


def assemble_host_stores(
    workspace_prompt: WorkspacePromptStore,
    graph_artifacts: GraphArtifactStore,
    jti_cache: JtiCacheRepository,
    locks: HostLockStore,
    daemon_liveness: DaemonLivenessStore,
    external_usage: ExternalUsageStore,
    host_lane: HostLaneStore,
    host_identity: HostIdentityStore,
    host_ingests: HostIngestStore,
    hub_tokens: HostHubTokenStore,
    hosted_runners: HostHostedRunnerStore,
    usage_limits: SubscriptionUsageLimitStore,
    settings: HostSettingsStore,
    workspaces: HostWorkspaceStore,
    subscriptions: HostSubscriptionStore,
    pass_snapshot: HostPassSnapshotStore,
    runner_audit: RunnerAudit,
) -> HostStores:
    """Collect registered adapters without constructing another instance."""
    return HostStores(
        workspace_prompt=workspace_prompt,
        graph_artifacts=graph_artifacts,
        jti_cache=jti_cache,
        locks=locks,
        daemon_liveness=daemon_liveness,
        external_usage=external_usage,
        host_lane=host_lane,
        host_identity=host_identity,
        host_ingests=host_ingests,
        hub_tokens=hub_tokens,
        hosted_runners=hosted_runners,
        usage_limits=usage_limits,
        settings=settings,
        workspaces=workspaces,
        subscriptions=subscriptions,
        pass_snapshot=pass_snapshot,
        runner_audit=runner_audit,
    )


def host_stores(connections: RunnerStoreConnections, clock: IClock) -> HostStores:
    """The host members over ``connections`` as one bundle: the one place outside the registry that builds them."""
    return assemble_host_stores(
        workspace_prompt=WorkspacePromptStore(connections),
        graph_artifacts=GraphArtifactStore(connections),
        jti_cache=JtiCacheRepository(connections, clock),
        locks=HostLockStore(),
        daemon_liveness=DaemonLivenessStore(connections),
        external_usage=ExternalUsageStore(connections),
        host_lane=HostLaneStore(connections),
        host_identity=HostIdentityStore(connections),
        host_ingests=HostIngestStore(connections),
        hub_tokens=HostHubTokenStore(connections),
        hosted_runners=HostHostedRunnerStore(connections),
        usage_limits=SubscriptionUsageLimitStore(connections),
        settings=HostSettingsStore(connections, clock),
        workspaces=HostWorkspaceStore(connections, clock),
        subscriptions=HostSubscriptionStore(connections, clock),
        pass_snapshot=HostPassSnapshotStore(connections, clock),
        runner_audit=build_runner_audit(connections),
    )


def build_runner_audit(connections: RunnerStoreConnections) -> RunnerAudit:
    """The cross-runner audit over the borrowed seam."""
    return RunnerAudit(connections)


def runner_invariant_checker(audit: IRunnerAudit, process: IProcessProbe) -> RunnerInvariants:
    """The bounded checker over its audit and caller-supplied process probe."""
    return RunnerInvariants(audit, process)


@adapter_model
@dataclass(frozen=True)
class HostStoreRefs:
    """The host adapters concept areas alias onto their own ports."""

    workspace_prompt: Ref[WorkspacePromptStore]
    graph_artifacts: Ref[GraphArtifactStore]
    jti_cache: Ref[JtiCacheRepository]
    locks: Ref[HostLockStore]
    daemon_liveness: Ref[DaemonLivenessStore]
    external_usage: Ref[ExternalUsageStore]
    host_lane: Ref[HostLaneStore]
    host_identity: Ref[HostIdentityStore]
    host_ingests: Ref[HostIngestStore]
    hub_tokens: Ref[HostHubTokenStore]
    hosted_runners: Ref[HostHostedRunnerStore]
    usage_limits: Ref[SubscriptionUsageLimitStore]
    settings: Ref[HostSettingsStore]
    workspaces: Ref[HostWorkspaceStore]
    subscriptions: Ref[HostSubscriptionStore]
    pass_snapshot: Ref[HostPassSnapshotStore]
    runner_audit: Ref[RunnerAudit]
    invariants: Ref[RunnerInvariants]
    bundle: Ref[HostStores]


def register_invariant_checker(registry: Registry) -> tuple[Ref[RunnerAudit], Ref[RunnerInvariants]]:
    """Declare the runner audit, aliased onto its port, and the checker over it, handing back the ``Ref`` of each."""
    runner_audit = registry.factory(build_runner_audit, lifetime=Lifetime.PROCESS)
    registry.alias(port(IRunnerAudit), runner_audit)
    return runner_audit, registry.factory(runner_invariant_checker, lifetime=Lifetime.PROCESS)


def register_host_stores(registry: Registry) -> HostStoreRefs:
    """Declare the host adapters and checker, handing their refs to the process root."""
    workspace_prompt = registry.service(WorkspacePromptStore, lifetime=Lifetime.PROCESS)
    graph_artifacts = registry.service(GraphArtifactStore, lifetime=Lifetime.PROCESS)
    jti_cache = registry.service(JtiCacheRepository, lifetime=Lifetime.PROCESS)
    locks = registry.service(HostLockStore, lifetime=Lifetime.PROCESS)
    daemon_liveness = registry.service(DaemonLivenessStore, lifetime=Lifetime.PROCESS)
    external_usage = registry.service(ExternalUsageStore, lifetime=Lifetime.PROCESS)
    host_lane = registry.service(HostLaneStore, lifetime=Lifetime.PROCESS)
    host_identity = registry.service(HostIdentityStore, lifetime=Lifetime.PROCESS)
    host_ingests = registry.service(HostIngestStore, lifetime=Lifetime.PROCESS)
    hub_tokens = registry.service(HostHubTokenStore, lifetime=Lifetime.PROCESS)
    hosted_runners = registry.service(HostHostedRunnerStore, lifetime=Lifetime.PROCESS)
    usage_limits = registry.service(SubscriptionUsageLimitStore, lifetime=Lifetime.PROCESS)
    settings = registry.service(HostSettingsStore, lifetime=Lifetime.PROCESS)
    workspaces = registry.service(HostWorkspaceStore, lifetime=Lifetime.PROCESS)
    subscriptions = registry.service(HostSubscriptionStore, lifetime=Lifetime.PROCESS)
    pass_snapshot = registry.service(HostPassSnapshotStore, lifetime=Lifetime.PROCESS)
    runner_audit, checker = register_invariant_checker(registry)
    bundle = registry.factory(assemble_host_stores, lifetime=Lifetime.PROCESS)
    transactions = registry.factory(host_transactions, lifetime=Lifetime.PROCESS)
    registry.alias(port(IHostTransactions), transactions)
    return HostStoreRefs(
        workspace_prompt=workspace_prompt,
        graph_artifacts=graph_artifacts,
        jti_cache=jti_cache,
        locks=locks,
        daemon_liveness=daemon_liveness,
        external_usage=external_usage,
        host_lane=host_lane,
        host_identity=host_identity,
        host_ingests=host_ingests,
        hub_tokens=hub_tokens,
        hosted_runners=hosted_runners,
        usage_limits=usage_limits,
        settings=settings,
        workspaces=workspaces,
        subscriptions=subscriptions,
        pass_snapshot=pass_snapshot,
        runner_audit=runner_audit,
        invariants=checker,
        bundle=bundle,
    )


def host_transactions(connections: RunnerStoreConnections, locks: HostLockStore) -> RunnerTransactions:
    """The host's unit-of-work opener, over its unbound connections."""
    return RunnerTransactions(connections, locks)


def offline_units(connections: RunnerStoreConnections, stores: HostStores) -> RunnerOfflineUnits:
    """The unit-of-work opener of a stopped host's store."""
    return RunnerOfflineUnits(connections, stores.locks)


def host_settings_apply_store(
    connections: RunnerStoreConnections,
    settings: HostSettingsStore,
    workspaces: HostWorkspaceStore,
    subscriptions: HostSubscriptionStore,
    runners: IHeldSettingsRecords,
    locks: HostLockStore,
) -> HostSettingsApplyStore:
    """The host settings document's unit of work over the host's records and each served runner's record."""
    return HostSettingsApplyStore(
        connections,
        settings=settings,
        workspaces=workspaces,
        subscriptions=subscriptions,
        runners=runners.records,
        locks=locks,
    )


def register_host_settings_apply(registry: Registry) -> Ref[HostSettingsApplyStore]:
    """Declare the host settings document's unit of work, for a host that serves settings, handing back its ``Ref``."""
    return registry.factory(host_settings_apply_store, lifetime=Lifetime.PROCESS)


def build_host_stores(
    engine: Engine, *, errors: RunnerStoreErrorFactory, clock: IClock, runner_id: str | None = None
) -> HostStores:
    """Build host stores over a borrowed engine, optionally binding cross-kind writes to a runner."""
    return host_stores(RunnerStoreConnections(engine, errors, runner_id), clock)


def assemble_runner_stores(
    lease_record: LeaseRecordStore,
    session: LeaseSessionStore,
    liveness: LeaseLivenessStore,
    resume_intent: LeaseResumeIntentStore,
    environments: EnvironmentStore,
    binding_recovery: BindingRecoveryStore,
    transcript_ledger: TranscriptLedgerStore,
    tokens: TokenStore,
    outbound: OutboundStore,
    overload: OverloadStore,
    asks: AskStore,
    pause: PauseStore,
    identity: RunnerIdentityStore,
    settings: RunnerSettingsStore,
    served_projects: ServedProjectsStore,
    takeover: TakeoverStore,
    requeue: RequeueStore,
    escalations: EscalationStore,
    usage: UsageStore,
    attachments: AttachmentStore,
    git_commit_declarations: GitCommitDeclarationStore,
    transactions: RunnerBoundTransactions,
    checks: CheckStore,
    elicitations: ElicitationStore,
    invocation_boundaries: InvocationBoundaryStore,
    selftest_results: SelfTestResultStore,
    lease_traces: LeaseTraceFactsStore,
    usage_limits: RunnerUsageLimitStore,
    execution_observations: ExecutionObservationStore,
) -> RunnerStores:
    """Collect one runner's registered adapters without constructing another instance."""
    return RunnerStores(
        lease_record=lease_record,
        session=session,
        liveness=liveness,
        resume_intent=resume_intent,
        environments=environments,
        binding_recovery=binding_recovery,
        transcript_ledger=transcript_ledger,
        tokens=tokens,
        outbound=outbound,
        overload=overload,
        asks=asks,
        pause=pause,
        identity=identity,
        settings=settings,
        served_projects=served_projects,
        takeover=takeover,
        requeue=requeue,
        escalations=escalations,
        usage=usage,
        attachments=attachments,
        git_commit_declarations=git_commit_declarations,
        transactions=transactions,
        checks=checks,
        elicitations=elicitations,
        invocation_boundaries=invocation_boundaries,
        selftest_results=selftest_results,
        lease_traces=lease_traces,
        usage_limits=usage_limits,
        execution_observations=execution_observations,
    )


def runner_store_bundle(connections: RunnerStoreConnections, clock: IClock) -> RunnerStores:
    """Compatibility builder using the same adapter constructors as the runner registry, over ``connections`` as
    bound — or not — as the caller made them."""
    identity, settings = settings_adapters(connections, clock)
    return assemble_runner_stores(
        identity=identity,
        settings=settings,
        lease_record=LeaseRecordStore(connections),
        session=LeaseSessionStore(connections),
        liveness=LeaseLivenessStore(connections),
        resume_intent=LeaseResumeIntentStore(connections),
        environments=EnvironmentStore(connections),
        binding_recovery=BindingRecoveryStore(connections),
        transcript_ledger=TranscriptLedgerStore(connections),
        tokens=TokenStore(connections),
        outbound=OutboundStore(connections),
        overload=OverloadStore(connections),
        asks=AskStore(connections),
        pause=PauseStore(connections),
        served_projects=ServedProjectsStore(connections),
        takeover=TakeoverStore(connections),
        requeue=RequeueStore(connections),
        escalations=EscalationStore(connections),
        usage=UsageStore(connections),
        attachments=AttachmentStore(connections),
        git_commit_declarations=GitCommitDeclarationStore(connections),
        transactions=RunnerBoundTransactions(connections, host_stores(connections, clock).locks),
        checks=CheckStore(connections),
        elicitations=ElicitationStore(connections),
        invocation_boundaries=InvocationBoundaryStore(connections),
        selftest_results=SelfTestResultStore(connections),
        lease_traces=LeaseTraceFactsStore(connections),
        usage_limits=RunnerUsageLimitStore(connections),
        execution_observations=ExecutionObservationStore(connections),
    )


def settings_adapters(
    connections: RunnerStoreConnections, clock: IClock
) -> tuple[RunnerIdentityStore, RunnerSettingsStore]:
    """The identity and settings adapters over one runner's connections."""
    return RunnerIdentityStore(connections), RunnerSettingsStore(connections, clock)


def runner_settings_adapters(engine: Engine, errors: RunnerStoreErrorFactory, clock: IClock) -> RunnerSettingsAdapters:
    """The identity and settings adapters of whichever runner a caller names, over the borrowed engine."""
    return RunnerSettingsAdapters(
        lambda runner_id: settings_adapters(RunnerStoreConnections(engine, errors, runner_id), clock)
    )


def register_runner_settings_adapters(registry: Registry) -> None:
    """Declare the identity and settings adapters of whichever runner a caller names, over the host's engine."""
    registry.factory(runner_settings_adapters, lifetime=Lifetime.PROCESS)


def runner_admissions(engine: Engine, errors: RunnerStoreErrorFactory, clock: IClock) -> RunnerAdmissions:
    """The admission of whichever runner a caller names, over runner-bound connections on the host's engine."""
    return RunnerAdmissions(
        lambda runner_id: runner_admission_store(RunnerBoundConnections(engine, errors, runner_id), clock)
    )


def register_runner_admissions(registry: Registry) -> Ref[RunnerAdmissions]:
    """Declare the admission of each runner the hub mints, over the host's engine and clock, answering its ``Ref``."""
    return registry.factory(runner_admissions, lifetime=Lifetime.PROCESS)


def runner_lease_records(engine: Engine, errors: RunnerStoreErrorFactory) -> RunnerLeaseRecords:
    """The lease-record reads of whichever runner a caller names, over the borrowed engine."""
    return RunnerLeaseRecords(lambda runner_id: LeaseRecordStore(RunnerStoreConnections(engine, errors, runner_id)))


def bound_connections(
    engine: Engine, errors: RunnerStoreErrorFactory, binding: RunnerStoreBinding
) -> RunnerBoundConnections:
    return RunnerBoundConnections(engine, errors, binding.runner_id)


def bound_settings(connections: RunnerBoundConnections, clock: IClock) -> RunnerSettingsStore:
    return RunnerSettingsStore(connections, clock)


def bound_external_usage(connections: RunnerBoundConnections) -> RunnerBoundExternalUsageStore:
    return RunnerBoundExternalUsageStore(connections)


def bound_transactions(connections: RunnerBoundConnections, locks: HostLockStore) -> RunnerBoundTransactions:
    return RunnerBoundTransactions(connections, locks)


def _register_bound[T](registry: Registry, adapter: type[T]) -> Ref[T]:
    """Register ``adapter`` once per runner over its bound connections. Registered as a service, its
    ``RunnerStoreConnections`` parameter would resolve the host's unbound ones."""

    def build(connections: RunnerBoundConnections) -> T:
        return cast("Callable[[RunnerStoreConnections], T]", adapter)(connections)

    build.__annotations__ = {"connections": RunnerBoundConnections, "return": adapter}
    build.__name__ = build.__qualname__ = f"bound_{adapter.__name__}"
    return registry.factory(build, lifetime=Lifetime.RUNNER)


@adapter_model
@dataclass(frozen=True)
class RunnerStoreRefs:
    """One runner's adapters, which concept areas alias onto their own ports."""

    connections: Ref[RunnerBoundConnections]
    external_usage: Ref[RunnerBoundExternalUsageStore]
    lease_record: Ref[LeaseRecordStore]
    session: Ref[LeaseSessionStore]
    liveness: Ref[LeaseLivenessStore]
    resume_intent: Ref[LeaseResumeIntentStore]
    environments: Ref[EnvironmentStore]
    binding_recovery: Ref[BindingRecoveryStore]
    transcript_ledger: Ref[TranscriptLedgerStore]
    tokens: Ref[TokenStore]
    outbound: Ref[OutboundStore]
    overload: Ref[OverloadStore]
    asks: Ref[AskStore]
    pause: Ref[PauseStore]
    identity: Ref[RunnerIdentityStore]
    settings: Ref[RunnerSettingsStore]
    served_projects: Ref[ServedProjectsStore]
    takeover: Ref[TakeoverStore]
    requeue: Ref[RequeueStore]
    escalations: Ref[EscalationStore]
    usage: Ref[UsageStore]
    attachments: Ref[AttachmentStore]
    git_commit_declarations: Ref[GitCommitDeclarationStore]
    transactions: Ref[RunnerBoundTransactions]
    checks: Ref[CheckStore]
    elicitations: Ref[ElicitationStore]
    invocation_boundaries: Ref[InvocationBoundaryStore]
    selftest_results: Ref[SelfTestResultStore]
    lease_traces: Ref[LeaseTraceFactsStore]
    usage_limits: Ref[RunnerUsageLimitStore]
    execution_observations: Ref[ExecutionObservationStore]
    bundle: Ref[RunnerStores]


def register_runner_stores(registry: Registry) -> RunnerStoreRefs:
    """Declare each runner's bound connections, adapters and bundle over the host's engine, errors and clock and the
    runner's binding; the connections again as the ``IRunnerBinding`` its routes check; and the per-runner settings
    adapters and lease-record reads of a caller that names its runner."""
    register_runner_settings_adapters(registry)
    registry.factory(runner_lease_records, lifetime=Lifetime.PROCESS)
    connections = registry.factory(bound_connections, lifetime=Lifetime.RUNNER)
    registry.alias(port(IRunnerBinding), connections)
    external_usage = registry.factory(bound_external_usage, lifetime=Lifetime.RUNNER)
    transactions = registry.factory(bound_transactions, lifetime=Lifetime.RUNNER)
    lease_record = _register_bound(registry, LeaseRecordStore)
    session = _register_bound(registry, LeaseSessionStore)
    liveness = _register_bound(registry, LeaseLivenessStore)
    resume_intent = _register_bound(registry, LeaseResumeIntentStore)
    environments = _register_bound(registry, EnvironmentStore)
    binding_recovery = _register_bound(registry, BindingRecoveryStore)
    transcript_ledger = _register_bound(registry, TranscriptLedgerStore)
    tokens = _register_bound(registry, TokenStore)
    outbound = _register_bound(registry, OutboundStore)
    overload = _register_bound(registry, OverloadStore)
    asks = _register_bound(registry, AskStore)
    pause = _register_bound(registry, PauseStore)
    identity = _register_bound(registry, RunnerIdentityStore)
    settings = registry.factory(bound_settings, lifetime=Lifetime.RUNNER)
    served_projects = _register_bound(registry, ServedProjectsStore)
    takeover = _register_bound(registry, TakeoverStore)
    requeue = _register_bound(registry, RequeueStore)
    escalations = _register_bound(registry, EscalationStore)
    usage = _register_bound(registry, UsageStore)
    attachments = _register_bound(registry, AttachmentStore)
    git_commit_declarations = _register_bound(registry, GitCommitDeclarationStore)
    checks = _register_bound(registry, CheckStore)
    elicitations = _register_bound(registry, ElicitationStore)
    invocation_boundaries = _register_bound(registry, InvocationBoundaryStore)
    selftest_results = _register_bound(registry, SelfTestResultStore)
    lease_traces = _register_bound(registry, LeaseTraceFactsStore)
    usage_limits = _register_bound(registry, RunnerUsageLimitStore)
    execution_observations = _register_bound(registry, ExecutionObservationStore)
    bundle = registry.factory(assemble_runner_stores, lifetime=Lifetime.RUNNER)
    return RunnerStoreRefs(
        connections=connections,
        external_usage=external_usage,
        lease_record=lease_record,
        session=session,
        liveness=liveness,
        resume_intent=resume_intent,
        environments=environments,
        binding_recovery=binding_recovery,
        transcript_ledger=transcript_ledger,
        tokens=tokens,
        outbound=outbound,
        overload=overload,
        asks=asks,
        pause=pause,
        identity=identity,
        settings=settings,
        served_projects=served_projects,
        takeover=takeover,
        requeue=requeue,
        escalations=escalations,
        usage=usage,
        attachments=attachments,
        git_commit_declarations=git_commit_declarations,
        transactions=transactions,
        checks=checks,
        elicitations=elicitations,
        invocation_boundaries=invocation_boundaries,
        selftest_results=selftest_results,
        lease_traces=lease_traces,
        usage_limits=usage_limits,
        execution_observations=execution_observations,
        bundle=bundle,
    )


def runner_admission_store(connections: RunnerStoreConnections, clock: IClock) -> RunnerAdmissionStore:
    """The admission of the runner ``connections`` is bound to."""
    identity, settings = settings_adapters(connections, clock)
    host = host_stores(connections, clock)
    return RunnerAdmissionStore(
        connections,
        identity=identity,
        settings=settings,
        hosted=host.hosted_runners,
        hub_tokens=host.hub_tokens,
        named_runners=host.runner_audit.named_runners,
    )


def runner_transfer_store(
    source: RunnerStoreConnections, into: RunnerStoreConnections, clock: IClock
) -> RunnerTransferStore:
    """The copy of one runner from ``source`` into ``into``, both bound to it, ``into``'s host members running the host
    half on the copy's transaction."""
    host = host_stores(into, clock)
    return RunnerTransferStore(
        source,
        into,
        host.host_ingests,
        host.hosted_runners,
        host.hub_tokens,
        host.runner_audit.named_runners,
    )


def runner_row_removal_store(connections: RunnerStoreConnections, clock: IClock) -> RunnerRowRemovalStore:
    """The removal of the rows of the runner ``connections`` is bound to."""
    host = host_stores(connections, clock)
    return RunnerRowRemovalStore(connections, host.hosted_runners, host.hub_tokens)


@dataclass(frozen=True)
class RunnerFileReads:
    """What a store file holds of one runner that an offline verb reads: its identity, open elicitations and takeovers,
    held bindings and served projects."""

    identity: RunnerIdentityStore
    elicitations: ElicitationStore
    takeover: TakeoverStore
    environments: EnvironmentStore
    served_projects: ServedProjectsStore


def runner_file_reads(connections: RunnerStoreConnections) -> RunnerFileReads:
    """The reads of the runner ``connections`` is bound to."""
    return RunnerFileReads(
        identity=RunnerIdentityStore(connections),
        elicitations=ElicitationStore(connections),
        takeover=TakeoverStore(connections),
        environments=EnvironmentStore(connections),
        served_projects=ServedProjectsStore(connections),
    )


def register_runner_store_files(registry: Registry) -> Ref[store_files.RunnerStoreFiles]:
    """Declare a command's reach into whole store files by URL over the wall clock it borrows, answering its ``Ref`` for
    the areas whose ports it provides."""
    registry.context(port(IClock), lifetime=Lifetime.COMMAND)
    return registry.factory(store_files.runner_store_files, lifetime=Lifetime.COMMAND)
