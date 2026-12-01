"""Chunk-scoped edge resolution for the operator-local, chunk-keyed worker verbs.

The runner holds no chunk entity (``bzh:facts-not-status``), so each resolver mints a typed
scope of the facts one chunk-keyed operation reads, from the read ports it is handed
(``bzh:dependency-injection``). The ``Request``-taking forms are bridges for the routes still
resolved through :class:`RunnerWiring`."""

from __future__ import annotations

from fastapi import Request

from blizzard.runner.api.wiring import RunnerWiring
from blizzard.runner.environments.repository import IReadEnvironmentRepository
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
    takeover: IReadTakeoverRepository,
    asks: IReadAskRepository,
    outbound: IReadOutboundRepository,
    requeue: IReadRequeueRepository,
) -> TakeoverOpenScope:
    """The :class:`TakeoverOpenScope` for ``chunk_id``."""
    active = lease_record.active_lease_for_chunk(chunk_id)
    newest = environments.newest_binding_for_chunk(chunk_id)
    return TakeoverOpenScope(
        chunk_id=chunk_id,
        open_takeover=takeover.open_takeover_for_chunk(chunk_id),
        bindings=environments.bindings_for_chunk(chunk_id),
        active_lease=active,
        latest_lease_with_session=lease_record.latest_lease_with_session_for_chunk(chunk_id),
        latest_epoch=lease_record.latest_epoch(chunk_id),
        requeue_pending=chunk_id in requeue.pending_requeue_chunk_ids(),
        active_parked=active is not None and active.lease_id in asks.parked_lease_ids(),
        submission_pending=active is not None and active.lease_id in outbound.pending_submission_lease_ids(),
        workspace_id=newest.workspace_id if newest is not None else None,
    )


def takeover_close_scope(chunk_id: str, takeover: IReadTakeoverRepository) -> TakeoverCloseScope:
    """The :class:`TakeoverCloseScope` for ``chunk_id``."""
    return TakeoverCloseScope(chunk_id=chunk_id, open_takeover=takeover.open_takeover_for_chunk(chunk_id))


def resolved_requeue_scope(chunk_id: str, request: Request) -> RequeueScope:
    """:func:`requeue_scope` over the request's runner."""
    stores = RunnerWiring.of(request).read_stores()
    return requeue_scope(
        chunk_id,
        takeover=stores.takeover,
        escalations=stores.escalations,
        environments=stores.environments,
        requeue=stores.requeue,
    )


def resolved_takeover_open_scope(chunk_id: str, request: Request) -> TakeoverOpenScope:
    """:func:`takeover_open_scope` over the request's runner."""
    stores = RunnerWiring.of(request).read_stores()
    return takeover_open_scope(
        chunk_id,
        lease_record=stores.lease_record,
        environments=stores.environments,
        takeover=stores.takeover,
        asks=stores.asks,
        outbound=stores.outbound,
        requeue=stores.requeue,
    )


def resolved_takeover_close_scope(chunk_id: str, request: Request) -> TakeoverCloseScope:
    """:func:`takeover_close_scope` over the request's runner."""
    return takeover_close_scope(chunk_id, RunnerWiring.of(request).read_stores().takeover)
