"""``winter runner requeue`` — ``POST /chunks/{id}/requeues``.

Appends the fact that clears a chunk's local needs_human hold and returns immediately.
Read-only over its wiring (``bzh:controller-read-only``)."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from winter_fleet.runner.api.chunk_scope import requeue_scope
from winter_fleet.runner.api.problems import RUNNER_PROBLEM_MEDIA, problem
from winter_fleet.runner.leases.escalations import IReadEscalationRepository
from winter_fleet.runner.operator.requeue import ChunkNotRequeueable, RequeueBlockedByOpenTakeover, RequeueService
from winter_fleet.wire.requeue import RequeueResponse, RunnerRequeueRequest

router = APIRouter(prefix="/api", tags=["runner"])


@router.post(
    "/chunks/{chunk_id}/requeues",
    response_model=RequeueResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "The chunk's takeover is still open, or it cannot be requeued now.",
            "content": RUNNER_PROBLEM_MEDIA,
        }
    },
)
@inject_sync
def requeue_chunk(
    chunk_id: str,
    service: FromDishka[RequeueService],
    escalations: FromDishka[IReadEscalationRepository],
    request: RunnerRequeueRequest | None = None,
) -> RequeueResponse | JSONResponse:
    """Clear a needs_human chunk's local hold, carrying the optional body's note to the hub.

    ``409`` while the chunk's takeover is still open (end the interactive session first), while the chunk carries
    no open escalation (nothing needs_human to clear) or holds no environment here, or while its binding recovery
    or release is pending."""
    scope = requeue_scope(chunk_id, escalations=escalations)
    try:
        service.requeue(scope, note=request.note if request is not None else None)
    except RequeueBlockedByOpenTakeover as exc:
        return problem(status.HTTP_409_CONFLICT, "requeue_blocked_by_takeover", str(exc))
    except ChunkNotRequeueable as exc:
        return problem(status.HTTP_409_CONFLICT, "chunk_not_requeueable", str(exc))
    return RequeueResponse(chunk_id=chunk_id, requeued=True)
