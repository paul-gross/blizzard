"""Chunk-scoped edge resolution for the operator-local, chunk-keyed worker verbs.

The runner holds no chunk entity (``bzh:facts-not-status``), so each resolver mints a typed
scope of the facts one chunk-keyed operation reads, from the read ports it is handed
(``bzh:dependency-injection``)."""

from __future__ import annotations

from blizzard.runner.environments.repository import IReadEnvironmentRepository, IReadIdentifiedBindings
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository
from blizzard.runner.leases.asks import IReadAskRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository
from blizzard.runner.leases.operator_requests import IReadRequeueRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.leases.worker_lease import WorkerLease
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitScope
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository, TakeoverCloseScope, TakeoverOpenScope
from blizzard.runner.operator.requeue import RequeueScope


def resolved_git_commit_scope(worker: WorkerLease, environments: IReadEnvironmentRepository) -> GitCommitScope:
    """Load the authorized worker's chunk bindings for a commit declaration."""
    return GitCommitScope(worker=worker, bindings=tuple(environments.bindings_for_chunk(worker.lease.chunk_id)))


def requeue_scope(
    chunk_id: str,
    *,
    takeover: IReadTakeoverRepository,
    escalations: IReadEscalationRepository,
    environments: IReadEnvironmentRepository,
    requeue: IReadRequeueRepository,
) -> RequeueScope:
    """The :class:`RequeueScope` for ``chunk_id``."""
    return RequeueScope(
        chunk_id=chunk_id,
        open_takeover=takeover.open_takeover_for_chunk(chunk_id),
        open_escalation=escalations.open_escalation_for_chunk(chunk_id),
        held_environment_ids=tuple(b.environment_id for b in environments.bindings_for_chunk(chunk_id)),
        requeue_pending=chunk_id in requeue.pending_requeue_chunk_ids(),
    )


def takeover_open_scope(
    chunk_id: str,
    *,
    lease_record: IReadChunkLeaseRepository,
    environments: IReadEnvironmentRepository,
    identified_bindings: IReadIdentifiedBindings,
    takeover: IReadTakeoverRepository,
    asks: IReadAskRepository,
    outbound: IReadOutboundRepository,
    requeue: IReadRequeueRepository,
) -> TakeoverOpenScope:
    """The :class:`TakeoverOpenScope` for ``chunk_id``."""
    active = lease_record.active_lease_for_chunk(chunk_id)
    newest = environments.newest_binding_for_chunk(chunk_id)
    identified = identified_bindings.identified_held_bindings(chunk_id)
    return TakeoverOpenScope(
        chunk_id=chunk_id,
        open_takeover=takeover.open_takeover_for_chunk(chunk_id),
        bindings=[row.binding for row in identified],
        active_lease=active,
        latest_lease_with_session=lease_record.latest_lease_with_session_for_chunk(chunk_id),
        latest_epoch=lease_record.latest_epoch(chunk_id),
        requeue_pending=chunk_id in requeue.pending_requeue_chunk_ids(),
        active_parked=active is not None and active.lease_id in asks.parked_lease_ids(),
        submission_pending=active is not None and active.lease_id in outbound.pending_submission_lease_ids(),
        workspace_id=newest.workspace_id if newest is not None else None,
        binding_ids=tuple(row.binding_id for row in identified),
    )


def takeover_close_scope(chunk_id: str, takeover_id: str, takeover: IReadTakeoverRepository) -> TakeoverCloseScope:
    """The :class:`TakeoverCloseScope` for ending ``takeover_id`` on ``chunk_id``."""
    return TakeoverCloseScope(
        chunk_id=chunk_id,
        open_takeover=takeover.open_takeover_for_chunk(chunk_id),
        named_recorded=takeover.takeover_recorded(chunk_id, takeover_id),
    )
