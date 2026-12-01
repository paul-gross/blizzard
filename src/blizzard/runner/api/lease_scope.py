"""Shared lease-scoped authorization for the worker-facing routes.

Each rule is a function over the values and read ports it reads, which a route calls in its body, so its own request
validation answers first."""

from __future__ import annotations

from fastapi import Request, status
from fastapi.exceptions import HTTPException

from blizzard.foundation.platform_tracing.attributes import annotate_caller
from blizzard.foundation.tokens import TokenHash
from blizzard.runner.api.lease_token import presented_lease_token
from blizzard.runner.api.wiring import standing_worker_lease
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
    """Resolve ``lease_id`` to its lease regardless of closure, so a replayed or already-closed one is tolerated.

    Distinct from :func:`authorize_lease`: no token check, over every lease this runner ever minted. Raises the
    unknown-lease ``404``. This resolves identity, it does not authorize."""
    lease = lease_record.lease(lease_id)
    if lease is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no lease {lease_id}")
    return lease


def presented_worker_token(request: Request) -> str:
    """The lease token ``request`` presents, for the routes whose path names no lease (the OTLP receivers); a missing
    one is :func:`lease_for_presented_token`'s ``403``, answered before any store is resolved."""
    token = presented_lease_token(request)
    if token is None:
        raise _unauthorized_token()
    return token


def lease_for_presented_token(
    token: str,
    *,
    lease_record: IReadChunkLeaseRepository,
    takeover: IReadTakeoverRepository,
    tokens: IReadTokenRepository,
) -> Lease:
    """The lease ``token`` alone authorizes — the active lease, or an open takeover's reference lease. An unknown
    hash and a hash naming a closed lease are one ``403``, the same a missing token gets, which never says whether a
    lease exists."""
    lease_id = tokens.lease_for_token_hash(TokenHash(token).hex)
    if lease_id is None:
        raise _unauthorized_token()
    try:
        worker = standing_worker_lease(lease_id, lease_record, takeover)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise _unauthorized_token() from exc
        raise
    annotate_caller("worker")
    return worker.lease


def _unauthorized_token() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=str(LeaseTokenRejected("presented token does not authorize a lease")),
    )
