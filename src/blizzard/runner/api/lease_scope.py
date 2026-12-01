"""Shared lease-scoped authorization for the worker-facing routes.

Each rule is a function over the read ports it reads, which a route calls in its body, so its own request validation
answers first. The ``Request``-taking forms are bridges for the routes still resolved through :class:`RunnerWiring`."""

from __future__ import annotations

from fastapi import Request, status
from fastapi.exceptions import HTTPException

from blizzard.foundation.platform_tracing.attributes import annotate_caller
from blizzard.foundation.tokens import TokenHash
from blizzard.runner.api.lease_token import presented_lease_token
from blizzard.runner.api.wiring import RunnerWiring, standing_worker_lease
from blizzard.runner.auth.tokens import IReadTokenRepository
from blizzard.runner.leases.lease_auth import LeaseToken, LeaseTokenRejected
from blizzard.runner.leases.model import Lease
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.leases.worker_lease import WorkerLease
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository


def authorize_worker_lease(
    lease_id: str,
    token: str | None,
    *,
    lease_record: IReadChunkLeaseRepository,
    takeover: IReadTakeoverRepository,
    tokens: IReadTokenRepository,
) -> WorkerLease:
    """Resolve ``lease_id`` to its active lease — or the lease an open takeover names — and check the presented
    ``token``, or raise the unknown-lease ``404`` / bad-token ``403`` — before any hub call, so an unauthorized
    caller never learns the fleet's hub-wiring state. Keeps whether the lease is the active one or an open takeover's
    closed reference lease, for the verbs whose acceptance depends on it."""
    worker = standing_worker_lease(lease_id, lease_record, takeover)
    try:
        LeaseToken(token, tokens.lease_token_hash(lease_id)).require(lease_id)
    except LeaseTokenRejected as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    annotate_caller("worker")
    return worker


def authorize_lease(
    lease_id: str,
    token: str | None,
    *,
    lease_record: IReadChunkLeaseRepository,
    takeover: IReadTakeoverRepository,
    tokens: IReadTokenRepository,
) -> Lease:
    """:func:`authorize_worker_lease`, answering the lease alone."""
    return authorize_worker_lease(lease_id, token, lease_record=lease_record, takeover=takeover, tokens=tokens).lease


def read_lease(lease_id: str, lease_record: IReadChunkLeaseRepository) -> Lease:
    """Resolve ``lease_id`` to its lease regardless of closure — the two hook-fired routes
    that must keep tolerating a replayed or already-closed lease (session-end, heartbeat).

    Distinct from :func:`authorize_lease`: no token check, and it spans every lease this
    runner ever minted rather than only the active one. Raises the unknown-lease ``404``
    for an identifier naming no such lease. This resolves identity, it does not authorize."""
    lease = lease_record.lease(lease_id)
    if lease is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no lease {lease_id}")
    return lease


def authorized_lease(lease_id: str, request: Request) -> Lease:
    """:func:`authorize_lease` over the request's runner."""
    return authorized_worker_lease(lease_id, request).lease


def authorized_worker_lease(lease_id: str, request: Request) -> WorkerLease:
    """:func:`authorize_worker_lease` over the request's runner."""
    stores = RunnerWiring.of(request).read_stores()
    return authorize_worker_lease(
        lease_id,
        presented_lease_token(request),
        lease_record=stores.lease_record,
        takeover=stores.takeover,
        tokens=stores.tokens,
    )


def lease_for_presented_token(request: Request) -> Lease:
    """The lease the presented token alone authorizes — the active lease, or an open takeover's
    reference lease — for the routes whose path names no lease (the OTLP receivers). A missing
    token, an unknown hash and a hash naming a closed lease are one ``403`` that never says
    whether a lease exists; a wiring failure such as the store-free ``503`` still propagates."""
    wiring = RunnerWiring.of(request)
    refused = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=str(LeaseTokenRejected("presented token does not authorize a lease")),
    )
    token = presented_lease_token(request)
    if token is None:
        raise refused
    lease_id = wiring.read_stores().tokens.lease_for_token_hash(TokenHash(token).hex)
    if lease_id is None:
        raise refused
    try:
        worker = wiring.worker_lease_standing(lease_id)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise refused from exc
        raise
    annotate_caller("worker")
    return worker.lease


def resolved_lease(lease_id: str, request: Request) -> Lease:
    """:func:`read_lease` over the request's runner."""
    return read_lease(lease_id, RunnerWiring.of(request).read_stores().lease_record)
