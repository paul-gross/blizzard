"""The runner-local session-end endpoint — ``POST /api/leases/{lease_id}/session-end``.

Appends a durable session-end fact — the "declared done" signal. Recorded for every lease the
runner ever minted, a fact and not a status, so a replay or an already-closed lease is
harmless; an identifier naming no such lease is refused with ``404``."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter
from pydantic import BaseModel

from blizzard.runner.api.lease_scope import read_lease
from blizzard.runner.api.wiring import not_wired
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.leases.session import LeaseSessionService

router = APIRouter(prefix="/api", tags=["runner"])


class SessionEndResponse(BaseModel):
    """The recorded acknowledgement."""

    recorded: bool
    lease_id: str


@router.post("/leases/{lease_id}/session-end", response_model=SessionEndResponse)
@inject_sync
def session_end(
    lease_id: str,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    sessions: FromDishka[LeaseSessionService | None],
) -> SessionEndResponse:
    """Record a lease's session-end, stamped with the injected clock."""
    lease = read_lease(lease_id, lease_record)
    if sessions is None:
        raise not_wired("lease session service")
    sessions.record_session_end(lease)
    return SessionEndResponse(recorded=True, lease_id=lease_id)
