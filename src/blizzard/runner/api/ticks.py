from __future__ import annotations

from typing import Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from blizzard.foundation.instants import iso_utc
from blizzard.runner.api.problems import RUNNER_PROBLEM_MEDIA, problem
from blizzard.runner.api.wiring import not_wired
from blizzard.runner.loop.step_passes import HostPassStepper, PassResult, TickInProgress
from blizzard.runner.loop_wiring import RunnerStepper
from blizzard.wire.tick_passes import TickPassResponse

router = APIRouter(prefix="/api/ticks", tags=["ticks"])
host_router = APIRouter(prefix="/api/host/ticks", tags=["host"])

_IN_PROGRESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_409_CONFLICT: {
        "description": "A pass of the same lock is in progress, timed or requested.",
        "content": RUNNER_PROBLEM_MEDIA,
    }
}


def _response(result: PassResult) -> TickPassResponse:
    return TickPassResponse(
        started_at=iso_utc(result.started_at),
        finished_at=iso_utc(result.finished_at),
        outcome=result.outcome,
        error=result.error,
    )


def _in_progress() -> JSONResponse:
    return problem(status.HTTP_409_CONFLICT, "tick_in_progress", "a pass of the same lock is in progress")


@router.post("", response_model=TickPassResponse, responses=_IN_PROGRESS)
@inject_sync
def run_tick(stepper: FromDishka[RunnerStepper | None]) -> TickPassResponse | JSONResponse:
    if stepper is None:
        raise not_wired("runner stepper")
    try:
        return _response(stepper.request())
    except TickInProgress:
        return _in_progress()


@host_router.post("", response_model=TickPassResponse, responses=_IN_PROGRESS)
@inject_sync
def run_host_tick(stepper: FromDishka[HostPassStepper]) -> TickPassResponse | JSONResponse:
    try:
        return _response(stepper.request())
    except TickInProgress:
        return _in_progress()
