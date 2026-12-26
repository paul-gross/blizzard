"""The runner-store bundles and umbrella Protocols.

``RunnerStores`` is the frozen bundle of write-capable concept Protocol seams over the runner-scoped tables, every
adapter bound to one runner. ``RunnerReadStores`` narrows it statically, one field per concept typed to its ``IRead*``
twin, over the same adapter instances. ``IReadRunnerStore``/``IWriteRunnerStore`` compose every runner-scoped concept
Protocol into one seam.

``HostStores`` is its host-scoped sibling, built once per process beside it: the adapters over the tables that belong
to this host rather than to the runner it is bound to, and the one member exempt from the runner statement guard — the
runner audit, which reads across runners. ``HostReadStores`` is its read-only narrowing.
Host tables are reached only through it.

This module, not ``runner/store/``, is their home, since no Protocol may be declared there."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.auth.sign_in_checks import ISignInRecords
from winter_fleet.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository, IWriteBindingRecoveryRepository
from winter_fleet.runner.environments.repository import (
    EnvBinding,
    HostEnvBinding,
    IReadEnvironmentRepository,
    IWriteEnvironmentRepository,
)
from winter_fleet.runner.harness.selftest_result import (
    IReadSelfTestResultRepository,
    IWriteSelfTestResultRepository,
)
from winter_fleet.runner.harness.workspace_prompts import (
    IReadWorkspacePromptRepository,
    IWriteWorkspacePromptRepository,
)
from winter_fleet.runner.host_records.ports import IReadHostRecordRepository, IWriteHostRecordRepository
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.hosting.ports import (
    IReadHostedRunnerRepository,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hub.host_identity import IReadHostIdentityRepository, IWriteHostIdentityRepository
from winter_fleet.runner.hub.identity import (
    IReadRunnerIdentityRepository,
    IRunnerIdentityStore,
)
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository, IWriteOutboundRepository
from winter_fleet.runner.hub.sealed_tokens import IReadHubTokenRepository, IWriteHubTokenRepository
from winter_fleet.runner.hub.served_projects import IReadServedProjectsRepository, IWriteServedProjectsRepository
from winter_fleet.runner.leases.asks import IReadAskRepository, IWriteAskRepository
from winter_fleet.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from winter_fleet.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from winter_fleet.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from winter_fleet.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from winter_fleet.runner.leases.session import IReadLeaseSessionRepository, IWriteLeaseSessionRepository
from winter_fleet.runner.lifecycle.artifacts import IReadGraphArtifactRepository, IWriteGraphArtifactRepository
from winter_fleet.runner.lifecycle.daemon_liveness import IReadDaemonLivenessRepository, IWriteDaemonLivenessRepository
from winter_fleet.runner.lifecycle.judgement.checks import IReadCheckRepository, IWriteCheckRepository
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import IWriteGitCommitDeclarationRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository, IWriteTakeoverRepository
from winter_fleet.runner.settings.ports import (
    IReadHostPassSnapshot,
    IReadHostSettings,
    IReadRunnerSettings,
    IWriteHostSettings,
    IWriteRunnerSettings,
)
from winter_fleet.runner.throttle.pause import IReadPauseRepository, IWritePauseRepository
from winter_fleet.runner.throttle.usage_limits import (
    IReadRunnerUsageLimitRepository,
    IReadSubscriptionUsageLimitRepository,
    IWriteRunnerUsageLimitRepository,
    IWriteSubscriptionUsageLimitRepository,
)
from winter_fleet.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from winter_fleet.runner.transactions import IHostLocks, IRunnerUnits, RunnerReadTransaction
from winter_fleet.runner.transcripts.invocation_boundaries import (
    IReadInvocationBoundaryRepository,
    IWriteInvocationBoundaryRepository,
)
from winter_fleet.runner.transcripts.ledger import IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository
from winter_fleet.runner.transfer.rows import (
    IReadCarriedHostRows,
    IReadHostIngestRepository,
    IWriteCarriedHosting,
    IWriteCarriedHubTokenRepository,
    IWriteHostIngestRepository,
)
from winter_fleet.runner.usage.repository import (
    IReadExternalUsageRepository,
    IReadHostLaneRepository,
    IReadUsageRepository,
    IWriteExternalUsageRepository,
    IWriteHostLaneRepository,
    IWriteUsageRepository,
)

__all__ = [
    "HostReadStores",
    "HostStores",
    "IReadRunnerStore",
    "IRunnerAudit",
    "IRunnerBinding",
    "IWriteRunnerStore",
    "RunnerReadStores",
    "RunnerStores",
]


class IRunnerBinding(Protocol):
    """The runner a store is bound to: the id the host file configures for it, or ``None`` while it is bound to none."""

    @property
    def runner_id(self) -> str | None: ...


class IReadRunnerStore(
    IReadBindingRecoveryRepository,
    IReadChunkLeaseRepository,
    IReadLeaseSessionRepository,
    IReadLeaseLivenessRepository,
    IReadLeaseResumeIntentRepository,
    IReadEnvironmentRepository,
    IReadTranscriptLedgerRepository,
    IReadTokenRepository,
    IReadOutboundRepository,
    IReadOverloadRepository,
    IReadAskRepository,
    IReadPauseRepository,
    IReadRunnerIdentityRepository,
    IReadServedProjectsRepository,
    IReadTakeoverRepository,
    IReadRequeueRepository,
    IReadEscalationRepository,
    IReadUsageRepository,
    IReadAttachmentRepository,
    IReadGitCommitDeclarationRepository,
    IReadCheckRepository,
    IReadElicitationRepository,
    IReadInvocationBoundaryRepository,
    IReadSelfTestResultRepository,
    IReadLeaseTraces,
    IReadRunnerUsageLimitRepository,
    IReadExecutionObservationRepository,
    Protocol,
):
    """Read-only runner-store queries, every concept's read seam composed."""


class IWriteRunnerStore(
    IWriteBindingRecoveryRepository,
    IWriteLeaseRecordRepository,
    IWriteLeaseSessionRepository,
    IWriteLeaseLivenessRepository,
    IWriteLeaseResumeIntentRepository,
    IWriteEnvironmentRepository,
    IWriteTranscriptLedgerRepository,
    IWriteTokenRepository,
    IWriteOutboundRepository,
    IWriteOverloadRepository,
    IWriteAskRepository,
    IWritePauseRepository,
    IRunnerIdentityStore,
    IWriteServedProjectsRepository,
    IWriteTakeoverRepository,
    IWriteRequeueRepository,
    IWriteEscalationRepository,
    IWriteUsageRepository,
    IWriteAttachmentRepository,
    IWriteGitCommitDeclarationRepository,
    IWriteCheckRepository,
    IWriteElicitationRepository,
    IWriteInvocationBoundaryRepository,
    IWriteSelfTestResultRepository,
    IWriteLeaseTraces,
    IWriteRunnerUsageLimitRepository,
    IWriteExecutionObservationRepository,
    IReadRunnerStore,
    Protocol,
):
    """Read-write runner store, every concept's write seam composed."""


@dataclass(frozen=True)
class RunnerStores:
    """The wired concept-store collaborators, each typed to its write Protocol."""

    lease_record: IWriteLeaseRecordRepository
    session: IWriteLeaseSessionRepository
    liveness: IWriteLeaseLivenessRepository
    resume_intent: IWriteLeaseResumeIntentRepository
    environments: IWriteEnvironmentRepository
    binding_recovery: IWriteBindingRecoveryRepository
    transcript_ledger: IWriteTranscriptLedgerRepository
    tokens: IWriteTokenRepository
    outbound: IWriteOutboundRepository
    overload: IWriteOverloadRepository
    asks: IWriteAskRepository
    pause: IWritePauseRepository
    identity: IRunnerIdentityStore
    settings: IWriteRunnerSettings
    served_projects: IWriteServedProjectsRepository
    takeover: IWriteTakeoverRepository
    requeue: IWriteRequeueRepository
    escalations: IWriteEscalationRepository
    usage: IWriteUsageRepository
    attachments: IWriteAttachmentRepository
    git_commit_declarations: IWriteGitCommitDeclarationRepository
    #: The runner-bound opener of the lease- and runner-locked units, naming the runner it is bound to.
    transactions: IRunnerUnits
    checks: IWriteCheckRepository
    elicitations: IWriteElicitationRepository
    invocation_boundaries: IWriteInvocationBoundaryRepository
    selftest_results: IWriteSelfTestResultRepository
    lease_traces: IWriteLeaseTraces
    #: The runner's own usage-limit marks and floor clears — its floor when it spends no subscription.
    usage_limits: IWriteRunnerUsageLimitRepository
    #: The harness's sampled evidence of each lease's own execution, and the no-progress warnings it raised.
    execution_observations: IWriteExecutionObservationRepository


@dataclass(frozen=True)
class RunnerReadStores:
    """The read-only runner-store bundle — every field typed to its concept's read
    Protocol only, over the same instances :meth:`of` is given."""

    lease_record: IReadChunkLeaseRepository
    session: IReadLeaseSessionRepository
    liveness: IReadLeaseLivenessRepository
    resume_intent: IReadLeaseResumeIntentRepository
    environments: IReadEnvironmentRepository
    binding_recovery: IReadBindingRecoveryRepository
    transcript_ledger: IReadTranscriptLedgerRepository
    tokens: IReadTokenRepository
    outbound: IReadOutboundRepository
    overload: IReadOverloadRepository
    asks: IReadAskRepository
    pause: IReadPauseRepository
    identity: IReadRunnerIdentityRepository
    settings: IReadRunnerSettings
    served_projects: IReadServedProjectsRepository
    takeover: IReadTakeoverRepository
    requeue: IReadRequeueRepository
    escalations: IReadEscalationRepository
    usage: IReadUsageRepository
    attachments: IReadAttachmentRepository
    git_commit_declarations: IReadGitCommitDeclarationRepository
    checks: IReadCheckRepository
    elicitations: IReadElicitationRepository
    invocation_boundaries: IReadInvocationBoundaryRepository
    selftest_results: IReadSelfTestResultRepository
    lease_traces: IReadLeaseTraces
    usage_limits: IReadRunnerUsageLimitRepository
    execution_observations: IReadExecutionObservationRepository

    @classmethod
    def of(cls, stores: RunnerStores) -> RunnerReadStores:
        """Narrow ``stores`` to its read-only twin — every ``IWrite*`` field re-typed to its
        ``IRead*`` twin over the same instance, never a second one."""
        return cls(
            lease_record=stores.lease_record,
            session=stores.session,
            liveness=stores.liveness,
            resume_intent=stores.resume_intent,
            environments=stores.environments,
            binding_recovery=stores.binding_recovery,
            transcript_ledger=stores.transcript_ledger,
            tokens=stores.tokens,
            outbound=stores.outbound,
            overload=stores.overload,
            asks=stores.asks,
            pause=stores.pause,
            identity=stores.identity,
            settings=stores.settings,
            served_projects=stores.served_projects,
            takeover=stores.takeover,
            requeue=stores.requeue,
            escalations=stores.escalations,
            usage=stores.usage,
            attachments=stores.attachments,
            git_commit_declarations=stores.git_commit_declarations,
            checks=stores.checks,
            elicitations=stores.elicitations,
            invocation_boundaries=stores.invocation_boundaries,
            selftest_results=stores.selftest_results,
            lease_traces=stores.lease_traces,
            usage_limits=stores.usage_limits,
            execution_observations=stores.execution_observations,
        )


class IRunnerAudit(Protocol):
    """The reads that span every runner: the invariant checker's audit, which runners the store's identity rows name,
    and what a workspace's shared pool holds."""

    def connect(self) -> AbstractContextManager[Any]:
        """A store connection whose statements are exempt from the runner statement guard, closed on leaving the
        ``with``. Typed ``Any``: the audit runs driver statements of its own, and no driver type is named here."""
        ...

    def read_transaction(self) -> AbstractContextManager[Any]:
        """Like :meth:`connect`, inside one read transaction, so every statement on it sees the store as of one
        moment; rolled back and closed on leaving the ``with``."""
        ...

    def named_runners(self, *, transaction: RunnerReadTransaction | None = None) -> tuple[str, ...]:
        """The ids of the runners the store's identity rows name, oldest first — empty for a store none has joined —
        read in ``transaction`` when given."""
        ...

    def recorded_names(self) -> dict[str, RecordedName]:
        """Each runner's :class:`~winter_fleet.runner.hosting.names.RecordedName`, by id, read in one pass."""
        ...

    def unhosted_runners(self) -> tuple[str, ...]:
        """The runners an identity row names and no hosted row accounts for, once the store hosts any runner; none on
        a store hosting no runner yet."""
        ...

    def held_workspace_bindings(self, workspace_id: str) -> list[EnvBinding]:
        """Every runner's held bindings in the workspace's pool, plus every held binding naming no workspace (an
        unknown row only shrinks a pool), oldest first."""
        ...

    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]:
        """Host-wide held bindings, retaining their runner identities."""
        ...


class IWriteHostIngestRows(IWriteHostIngestRepository, IReadCarriedHostRows, Protocol): ...


class IWriteHostedRunnerRows(
    IWriteHostedRunnerRepository,
    IWriteCarriedHosting,
    Protocol,
):
    """The hosted runners, with the host half an admission, a copy and a removal each write on their own
    transaction."""


class IWriteHubTokenRows(
    IWriteCarriedHubTokenRepository,
    IWriteHubTokenRepository,
    IWriteAdmittedHubToken,
    Protocol,
):
    """The sealed hub tokens, with the row an admission, a copy and a removal each write on their own transaction."""


@dataclass(frozen=True)
class HostStores:
    """The wired host-scoped collaborators, each typed to its write Protocol, bar the read-only ``pass_snapshot``, plus
    the named member exempt from the runner statement guard."""

    workspace_prompt: IWriteWorkspacePromptRepository
    graph_artifacts: IWriteGraphArtifactRepository
    jti_cache: IJtiCache
    #: Each signed-in person's last confirmation and refusal by the hub.
    sign_in_checks: ISignInRecords
    locks: IHostLocks
    daemon_liveness: IWriteDaemonLivenessRepository
    external_usage: IWriteExternalUsageRepository
    host_lane: IWriteHostLaneRepository
    host_identity: IWriteHostIdentityRepository
    #: The host half of a runner transfer into this store, and the ingests it recorded.
    host_ingests: IWriteHostIngestRows
    #: Each runner's hub token, sealed under the host's key; every statement names its runner.
    hub_tokens: IWriteHubTokenRows
    #: The runners this host holds and the facts each one's state derives from; every statement names its runner.
    hosted_runners: IWriteHostedRunnerRows
    #: Each subscription's usage-limit marks and floor clears, shared by every runner spending it.
    usage_limits: IWriteSubscriptionUsageLimitRepository
    #: The host's own settings record: its host-level pass and session keys.
    settings: IWriteHostSettings
    #: The host's workspace records and their lifecycle facts, each change row beside the host's own.
    workspaces: IWriteHostRecordRepository
    #: The host's subscription records and their lifecycle facts, each change row beside the host's own.
    subscriptions: IWriteHostRecordRepository
    #: The settings record and both kinds' records read together, as a host pass takes them; it writes nothing.
    pass_snapshot: IReadHostPassSnapshot
    #: Exempt: reads every runner's rows at once — the invariant audit, ``init``'s which-runners read, and a workspace
    #: pool's held read.
    runner_audit: IRunnerAudit

    def records_of(self, kind: RecordKind) -> IWriteHostRecordRepository:
        """The host's records of ``kind``."""
        return self.workspaces if kind is RecordKind.WORKSPACE else self.subscriptions


@dataclass(frozen=True)
class HostReadStores:
    """The read-only host-store bundle — the host-scoped concepts typed to their read Protocols, over the same
    instances :meth:`of` is given; the exempt member is not carried."""

    workspace_prompt: IReadWorkspacePromptRepository
    graph_artifacts: IReadGraphArtifactRepository
    daemon_liveness: IReadDaemonLivenessRepository
    external_usage: IReadExternalUsageRepository
    host_identity: IReadHostIdentityRepository
    host_lane: IReadHostLaneRepository
    host_ingests: IReadHostIngestRepository
    hub_tokens: IReadHubTokenRepository
    hosted_runners: IReadHostedRunnerRepository
    usage_limits: IReadSubscriptionUsageLimitRepository
    settings: IReadHostSettings
    workspaces: IReadHostRecordRepository
    subscriptions: IReadHostRecordRepository
    pass_snapshot: IReadHostPassSnapshot

    def records_of(self, kind: RecordKind) -> IReadHostRecordRepository:
        """The host's records of ``kind``."""
        return self.workspaces if kind is RecordKind.WORKSPACE else self.subscriptions

    @classmethod
    def of(cls, stores: HostStores) -> HostReadStores:
        return cls(
            workspace_prompt=stores.workspace_prompt,
            graph_artifacts=stores.graph_artifacts,
            daemon_liveness=stores.daemon_liveness,
            external_usage=stores.external_usage,
            host_identity=stores.host_identity,
            host_lane=stores.host_lane,
            host_ingests=stores.host_ingests,
            hub_tokens=stores.hub_tokens,
            hosted_runners=stores.hosted_runners,
            usage_limits=stores.usage_limits,
            settings=stores.settings,
            workspaces=stores.workspaces,
            subscriptions=stores.subscriptions,
            pass_snapshot=stores.pass_snapshot,
        )
