"""The leases area's aliases onto the runner store adapters it is handed, and each runner child's lease services."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from winter_fleet.runner.leases.activity import LocalLeaseService
from winter_fleet.runner.leases.asks import IReadAskRepository, IWriteAskRepository, ask_service
from winter_fleet.runner.leases.chunk_hold import IReadChunkHolds
from winter_fleet.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from winter_fleet.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from winter_fleet.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from winter_fleet.runner.leases.liveness import (
    IReadLeaseLivenessRepository,
    IWriteLeaseLivenessRepository,
    LeaseLivenessService,
)
from winter_fleet.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from winter_fleet.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from winter_fleet.runner.leases.session import (
    IReadLeaseSessionRepository,
    IWriteLeaseSessionRepository,
    LeaseSessionService,
)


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
    asks: Ref[IWriteAskRepository],
    elicitations: Ref[IWriteElicitationRepository],
    escalations: Ref[IWriteEscalationRepository],
    execution_observations: Ref[IWriteExecutionObservationRepository],
    git_commit_declarations: Ref[IReadGitCommitDeclarationRepository],
    attachments: Ref[IWriteAttachmentRepository],
    requeue: Ref[IWriteRequeueRepository],
    overload: Ref[IWriteOverloadRepository],
    chunk_holds: Ref[IReadChunkHolds],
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
    registry.alias(port(IReadChunkHolds), chunk_holds)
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


def register_host_free(registry: Registry) -> None:
    """Declare each runner child's lease service unsupplied, for the host-free graph."""
    registry.factory(unsupplied(LocalLeaseService, label="lease service"), lifetime=Lifetime.RUNNER)
