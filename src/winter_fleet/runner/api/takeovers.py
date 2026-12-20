"""``winter runner takeover`` — ``POST``/``PATCH /chunks/{id}/takeovers``.

``POST`` opens a takeover and returns the adapter-composed interactive command plus its
workdir — the daemon never touches a TTY; ``PATCH`` marks it ended. ``GET /takeovers``
lists every one still open, the stranded-takeover recovery surface."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from winter_fleet.foundation.instants import iso_utc
from winter_fleet.runner.api.chunk_scope import takeover_close_scope, takeover_open_scope
from winter_fleet.runner.api.problems import RUNNER_PROBLEM_MEDIA, problem
from winter_fleet.runner.environments.repository import IReadEnvironmentRepository, IReadIdentifiedBindings
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository
from winter_fleet.runner.leases.asks import IReadAskRepository
from winter_fleet.runner.leases.operator_requests import IReadRequeueRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import (
    ChunkNotTakeable,
    IReadTakeoverRepository,
    LiveWorkerConflict,
    SubmissionPending,
    TakeoverEndedElsewhere,
    TakeoverError,
    TakeoverNotFound,
    TakeoverOwnerUnresolvable,
    TakeoverService,
)
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.wire.runner_status import OpenTakeoverListResponse
from winter_fleet.wire.runner_status import OpenTakeoverView as OpenTakeoverViewWire
from winter_fleet.wire.takeover import TakeoverEndResponse, TakeoverOpenResponse, TakeoverRequest

router = APIRouter(prefix="/api", tags=["runner"])

#: The problem code each refusal of a takeover's open answers with.
_OPEN_REFUSALS: dict[type[TakeoverError], str] = {
    ChunkNotTakeable: "chunk_not_takeable",
    LiveWorkerConflict: "live_worker_conflict",
    SubmissionPending: "submission_pending",
    TakeoverOwnerUnresolvable: "takeover_owner_unavailable",
}


@router.post(
    "/chunks/{chunk_id}/takeovers",
    response_model=TakeoverOpenResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "The chunk is not takeable here, a live worker runs without force, its attempt already"
            " submitted, or its session's owner is unavailable.",
            "content": RUNNER_PROBLEM_MEDIA,
        }
    },
)
@inject_sync
def open_takeover(
    chunk_id: str,
    request_body: TakeoverRequest,
    service: FromDishka[TakeoverService],
    lease_record: FromDishka[IReadChunkLeaseRepository],
    environments: FromDishka[IReadEnvironmentRepository],
    identified_bindings: FromDishka[IReadIdentifiedBindings],
    takeover: FromDishka[IReadTakeoverRepository],
    asks: FromDishka[IReadAskRepository],
    outbound: FromDishka[IReadOutboundRepository],
    requeue: FromDishka[IReadRequeueRepository],
) -> TakeoverOpenResponse | JSONResponse:
    """Open a takeover over a parked chunk with no running attempt (``409`` otherwise).

    ``force`` supersedes a live worker attempt instead of refusing, consuming no retry
    and recording no escalation."""
    scope = takeover_open_scope(
        chunk_id,
        lease_record=lease_record,
        environments=environments,
        identified_bindings=identified_bindings,
        takeover=takeover,
        asks=asks,
        outbound=outbound,
        requeue=requeue,
    )
    try:
        opened = service.open(scope, force=request_body.force)
    except (ChunkNotTakeable, LiveWorkerConflict, SubmissionPending, TakeoverOwnerUnresolvable) as exc:
        return problem(status.HTTP_409_CONFLICT, _OPEN_REFUSALS[type(exc)], str(exc))
    return TakeoverOpenResponse(
        takeover_id=opened.takeover_id,
        command=opened.command,
        workdir=opened.workdir,
        env=opened.env,
        harness_id=opened.harness_id,
    )


@router.patch(
    "/chunks/{chunk_id}/takeovers/{takeover_id}",
    response_model=TakeoverEndResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "A different takeover holds the chunk: the named one has ended, or was never opened on it.",
            "content": RUNNER_PROBLEM_MEDIA,
        }
    },
)
@inject_sync
def end_takeover(
    chunk_id: str,
    takeover_id: str,
    service: FromDishka[TakeoverService],
    takeover: FromDishka[IReadTakeoverRepository],
) -> TakeoverEndResponse | JSONResponse:
    """Mark a takeover ended. Succeeds while none is open; refused while a different takeover holds the chunk."""
    scope = takeover_close_scope(chunk_id, takeover_id, takeover)
    try:
        service.close(scope, takeover_id)
    except TakeoverEndedElsewhere as exc:
        return problem(status.HTTP_404_NOT_FOUND, "takeover_ended", str(exc))
    except TakeoverNotFound as exc:
        return problem(status.HTTP_404_NOT_FOUND, "takeover_not_found", str(exc))
    return TakeoverEndResponse(takeover_id=takeover_id, ended=True)


@router.get("/takeovers", response_model=OpenTakeoverListResponse)
@inject_sync
def list_open_takeovers(service: FromDishka[RunnerStatusService]) -> OpenTakeoverListResponse:
    """Every takeover still open — the recovery surface for a stranded one."""
    return open_takeover_list(service)


def open_takeover_list(service: RunnerStatusService) -> OpenTakeoverListResponse:
    return OpenTakeoverListResponse(
        items=[
            OpenTakeoverViewWire(
                chunk_id=t.chunk_id,
                takeover_id=t.takeover_id,
                held_since=iso_utc(t.held_since),
                harness_id=t.harness_id,
            )
            for t in service.open_takeovers()
        ]
    )
