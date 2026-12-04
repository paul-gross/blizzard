"""The leases area's aliases onto the runner store adapters it is handed, and each runner child's lease services."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.leases.asks import AskService, IReadAskRepository, IWriteAskRepository, ask_service
from blizzard.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from blizzard.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from blizzard.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from blizzard.runner.leases.lease_lock import IWriteLeaseLock
from blizzard.runner.leases.liveness import (
    IReadLeaseLivenessRepository,
    IWriteLeaseLivenessRepository,
    LeaseLivenessService,
)
from blizzard.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from blizzard.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from blizzard.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from blizzard.runner.leases.session import (
    IReadLeaseSessionRepository,
    IWriteLeaseSessionRepository,
    LeaseSessionService,
)
from blizzard.runner.store_label import RUNNER_STORE


def register_runner_services(registry: Registry) -> None:
    """Each runner child's ask, liveness and session services, over its registered lease ports."""
    registry.factory(ask_service, lifetime=Lifetime.RUNNER)
    registry.service(LeaseLivenessService, lifetime=Lifetime.RUNNER)
    registry.service(LeaseSessionService, lifetime=Lifetime.RUNNER)


def register_runner_store_ports(
    registry: Registry,
    lease_record: Ref[IWriteLeaseRecordRepository],
    session: Ref[IWriteLeaseSessionRepository],
    liveness: Ref[IWriteLeaseLivenessRepository],
    resume_intent: Ref[IWriteLeaseResumeIntentRepository],
    lease_lock: Ref[IWriteLeaseLock],
    asks: Ref[IWriteAskRepository],
    elicitations: Ref[IWriteElicitationRepository],
    escalations: Ref[IWriteEscalationRepository],
    execution_observations: Ref[IWriteExecutionObservationRepository],
    git_commit_declarations: Ref[IReadGitCommitDeclarationRepository],
    attachments: Ref[IWriteAttachmentRepository],
    requeue: Ref[IWriteRequeueRepository],
    overload: Ref[IWriteOverloadRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadChunkLeaseRepository), lease_record)
    registry.alias(port(IWriteLeaseRecordRepository), lease_record)
    registry.alias(port(IReadLeaseSessionRepository), session)
    registry.alias(port(IWriteLeaseSessionRepository), session)
    registry.alias(port(IReadLeaseLivenessRepository), liveness)
    registry.alias(port(IWriteLeaseLivenessRepository), liveness)
    registry.alias(port(IReadLeaseResumeIntentRepository), resume_intent)
    registry.alias(port(IWriteLeaseResumeIntentRepository), resume_intent)
    registry.alias(port(IWriteLeaseLock), lease_lock)
    registry.alias(port(IReadAskRepository), asks)
    registry.alias(port(IWriteAskRepository), asks)
    registry.alias(port(IReadElicitationRepository), elicitations)
    registry.alias(port(IWriteElicitationRepository), elicitations)
    registry.alias(port(IReadEscalationRepository), escalations)
    registry.alias(port(IWriteEscalationRepository), escalations)
    registry.alias(port(IReadExecutionObservationRepository), execution_observations)
    registry.alias(port(IWriteExecutionObservationRepository), execution_observations)
    registry.alias(port(IReadGitCommitDeclarationRepository), git_commit_declarations)
    registry.alias(port(IReadAttachmentRepository), attachments)
    registry.alias(port(IWriteAttachmentRepository), attachments)
    registry.alias(port(IReadRequeueRepository), requeue)
    registry.alias(port(IWriteRequeueRepository), requeue)
    registry.alias(port(IReadOverloadRepository), overload)
    registry.alias(port(IWriteOverloadRepository), overload)


def served_asks(asks: AskService) -> AskService | None:
    return asks


def served_lease_liveness(liveness: LeaseLivenessService) -> LeaseLivenessService | None:
    return liveness


def served_lease_sessions(sessions: LeaseSessionService) -> LeaseSessionService | None:
    return sessions


def served_ask_reads(asks: IReadAskRepository) -> IReadAskRepository | None:
    return asks


def register_served(registry: Registry) -> None:
    """Each runner child's asks, lease liveness and sessions as the served app reads them."""
    registry.factory(served_asks, lifetime=Lifetime.RUNNER)
    registry.factory(served_lease_liveness, lifetime=Lifetime.RUNNER)
    registry.factory(served_lease_sessions, lifetime=Lifetime.RUNNER)
    registry.factory(served_ask_reads, lifetime=Lifetime.RUNNER)


def register_store_free(registry: Registry) -> None:
    """Declare this area's store ports and services on a graph with no store: each read absent, and each service
    and optional read ``None``."""
    for read in (
        IReadChunkLeaseRepository,
        IReadAttachmentRepository,
        IReadAskRepository,
        IReadRequeueRepository,
        IReadEscalationRepository,
    ):
        registry.absent(port(read), lifetime=Lifetime.RUNNER, label=RUNNER_STORE)
    registry.optional(port(IReadAskRepository), None, lifetime=Lifetime.RUNNER)
    registry.optional(port(AskService), None, lifetime=Lifetime.RUNNER)
    registry.optional(port(LeaseLivenessService), None, lifetime=Lifetime.RUNNER)
    registry.optional(port(LeaseSessionService), None, lifetime=Lifetime.RUNNER)


def register_host_free(registry: Registry) -> None:
    """Declare each runner child's lease service unsupplied, for the host-free graph."""
    registry.factory(unsupplied(LocalLeaseService, label="lease service"), lifetime=Lifetime.RUNNER)
