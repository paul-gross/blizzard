"""Fact-egress operator-plane routes. The export is hub-wide, shared by every tenant, so status and the writes alike
gate on the hub-level :attr:`~winter_fleet.hub.auth.permissions.Permission.EXPORT_ADMIN`."""

from __future__ import annotations

from functools import partial

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.hub.api import problems, problems_runners
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import require_hub
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.observability.egress.backfill import (
    BackfillUnavailable,
    BackfillWindowRefused,
    EgressBackfill,
)
from winter_fleet.hub.domain.observability.egress.reset import EgressReset, ResetRefused, ResetUnavailable
from winter_fleet.hub.domain.observability.egress.status import EgressStatusReader
from winter_fleet.wire.egress import (
    EgressBackfillCount,
    EgressBackfillRequest,
    EgressBackfillResponse,
    EgressDatasetStatus,
    EgressResetRequest,
    EgressResetResponse,
    EgressStatusResponse,
)

router = APIRouter(prefix="/api/egress", tags=["egress"], dependencies=[Depends(reject_runner_principal)])


@router.get(
    "/status", response_model=EgressStatusResponse, dependencies=[Depends(require_hub(Permission.EXPORT_ADMIN))]
)
@inject_sync
def egress_status(status: FromDishka[EgressStatusReader]) -> EgressStatusResponse:
    """Export on, off or rejected, each dataset's cursor and lag, the last pass and file, the last error and the
    free space."""
    read = status.read()
    return EgressStatusResponse(
        state=read.state,
        rejected_setting=read.rejected_setting,
        rejected_value=read.rejected_value,
        directory=read.directory,
        format=read.format,
        datasets=[
            EgressDatasetStatus(
                name=d.name, cursor_at=iso_utc(d.cursor_at) if d.cursor_at else None, lag_seconds=d.lag_seconds
            )
            for d in read.datasets
        ],
        last_pass_at=iso_utc(read.last_pass_at) if read.last_pass_at else None,
        last_pass_dataset=read.last_pass_dataset,
        last_pass_row_count=read.last_pass_row_count,
        last_file=read.last_file,
        last_error_at=iso_utc(read.last_error_at) if read.last_error_at else None,
        last_error_message=read.last_error_message,
        last_error_ongoing=read.last_error_ongoing,
        free_bytes=read.free_bytes,
        min_free_bytes=read.min_free_bytes,
        backfill_max_window_seconds=read.backfill_max_window_seconds,
    )


@router.post("/reset", response_model=EgressResetResponse, dependencies=[Depends(require_hub(Permission.EXPORT_ADMIN))])
@inject_sync
def egress_reset(request: EgressResetRequest, reset: FromDishka[EgressReset]) -> EgressResetResponse:
    """Move one dataset's cursor to an instant and record the moved window. An unconfigured dataset or a future
    instant is 422, and a reset while the export is off or rejected is 409."""
    try:
        result = reset.reset(request.dataset, as_utc(request.to))
    except ResetRefused as exc:
        raise ProblemHTTPException(partial(problems_runners.egress_reset_refused_problem, exc)) from exc
    except ResetUnavailable as exc:
        raise ProblemHTTPException(partial(problems_runners.egress_reset_unavailable_problem, exc)) from exc
    return EgressResetResponse(
        dataset=result.dataset,
        from_at=iso_utc(result.previous) if result.previous else None,
        to_at=iso_utc(result.moved_to),
        direction=result.direction,
    )


@router.post(
    "/backfill",
    response_model=EgressBackfillResponse,
    dependencies=[Depends(require_hub(Permission.EXPORT_ADMIN))],
)
@inject_sync
def egress_backfill(request: EgressBackfillRequest, backfill: FromDishka[EgressBackfill]) -> EgressBackfillResponse:
    """Write the rows of ``[since, until)`` again as the live export would, without moving a cursor. A bad window
    — inverted, too wide, or reaching past now — or dataset is 422, a wet backfill while the export is off or
    rejected is 409 (a dry run only counts, so it runs), and a writer that refuses is 502 with the counts
    committed before."""
    try:
        result = backfill.backfill(
            as_utc(request.since), as_utc(request.until), dataset=request.dataset, dry_run=request.dry_run
        )
    except BackfillWindowRefused as exc:
        raise ProblemHTTPException(partial(problems_runners.egress_backfill_window_refused_problem, exc)) from exc
    except BackfillUnavailable as exc:
        raise ProblemHTTPException(partial(problems_runners.egress_backfill_unavailable_problem, exc)) from exc
    counts = [EgressBackfillCount(dataset=c.dataset, rows=c.rows, files=c.files) for c in result.datasets]
    if result.failure is not None:
        raise ProblemHTTPException(partial(problems.egress_backfill_failed_problem, result.failure.cause.value, counts))
    return EgressBackfillResponse(dry_run=result.dry_run, datasets=counts)
