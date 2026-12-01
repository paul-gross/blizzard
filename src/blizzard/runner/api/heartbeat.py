"""The runner-local heartbeat endpoint — ``POST /api/heartbeat``.

Posted with the lease id the caller inherited from its spawn environment
(``BLIZZARD_LEASE_ID``); the daemon appends a heartbeat fact to its store and is the
only writer of that file, read-only over its wiring (``bzh:controller-read-only``)."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter
from pydantic import BaseModel

from blizzard.runner.api.lease_scope import read_lease
from blizzard.runner.api.wiring import not_wired
from blizzard.runner.leases.liveness import LeaseLivenessService
from blizzard.runner.leases.record import IReadChunkLeaseRepository

router = APIRouter(prefix="/api", tags=["runner"])


class HeartbeatRequest(BaseModel):
    """A worker's heartbeat: the lease it inherited at spawn (``BLIZZARD_LEASE_ID``)."""

    lease_id: str


class HeartbeatResponse(BaseModel):
    """The recorded acknowledgement."""

    recorded: bool
    lease_id: str


@router.post("/heartbeat", response_model=HeartbeatResponse)
@inject_sync
def heartbeat(
    request_body: HeartbeatRequest,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    liveness: FromDishka[LeaseLivenessService | None],
) -> HeartbeatResponse:
    """Record a lease heartbeat, stamped with the injected clock."""
    lease = read_lease(request_body.lease_id, lease_record)
    if liveness is None:
        raise not_wired("lease liveness service")
    liveness.record_heartbeat(lease)
    return HeartbeatResponse(recorded=True, lease_id=request_body.lease_id)
