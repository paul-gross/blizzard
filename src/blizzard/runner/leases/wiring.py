"""The leases area's aliases onto the runner store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Ref, Registry, port
from blizzard.runner.leases.asks import IReadAskRepository, IWriteAskRepository
from blizzard.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from blizzard.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from blizzard.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from blizzard.runner.leases.lease_lock import IWriteLeaseLock
from blizzard.runner.leases.liveness import IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository
from blizzard.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from blizzard.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from blizzard.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from blizzard.runner.leases.session import IReadLeaseSessionRepository, IWriteLeaseSessionRepository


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
