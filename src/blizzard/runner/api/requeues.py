"""``blizzard runner requeue`` — ``POST /chunks/{id}/requeues``.

Appends the fact that clears a chunk's local needs_human hold and returns immediately.
Read-only over its wiring (``bzh:controller-read-only``)."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.exceptions import HTTPException

from blizzard.runner.api.chunk_scope import requeue_scope
from blizzard.runner.environments.repository import IReadEnvironmentRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository
from blizzard.runner.leases.operator_requests import IReadRequeueRepository
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository
from blizzard.runner.operator.requeue import ChunkNotRequeueable, RequeueBlockedByOpenTakeover, RequeueService
from blizzard.wire.requeue import RequeueResponse

router = APIRouter(prefix="/api", tags=["runner"])


@router.post("/chunks/{chunk_id}/requeues", response_model=RequeueResponse, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def requeue_chunk(
    chunk_id: str,
    service: FromDishka[RequeueService],
    takeover: FromDishka[IReadTakeoverRepository],
    escalations: FromDishka[IReadEscalationRepository],
    environments: FromDishka[IReadEnvironmentRepository],
    requeue: FromDishka[IReadRequeueRepository],
) -> RequeueResponse:
    """Clear a needs_human chunk's local hold.

    ``409`` while the chunk's takeover is still open (end the interactive session first),
    or while the chunk carries no open escalation (nothing needs_human to clear)."""
    scope = requeue_scope(
        chunk_id, takeover=takeover, escalations=escalations, environments=environments, requeue=requeue
    )
    try:
        service.requeue(scope)
    except (RequeueBlockedByOpenTakeover, ChunkNotRequeueable) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return RequeueResponse(chunk_id=chunk_id, requeued=True)
