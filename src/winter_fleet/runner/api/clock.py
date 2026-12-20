"""The host clock routes, mounted only on a host running the fenced controlled clock."""

from __future__ import annotations

from datetime import timedelta

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse

from winter_fleet.foundation.clock import ClockBackwards, ClockMove, ControlledClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.wire.clock import ClockMoveRequest, ClockMoveResponse, ClockReading

host_clock_router = APIRouter(prefix="/api/host/clock", tags=["host"], include_in_schema=False)


@host_clock_router.get("", response_model=ClockReading)
@inject_sync
def read_clock(clock: FromDishka[ControlledClock]) -> ClockReading:
    return ClockReading(now=iso_utc(clock.now()))


@host_clock_router.post("", response_model=ClockMoveResponse)
@inject_sync
def move_clock(body: ClockMoveRequest, clock: FromDishka[ControlledClock]) -> ClockMoveResponse | JSONResponse:
    try:
        if body.to is not None:
            move: ClockMove = clock.set(body.to)
        else:
            assert body.advance_seconds is not None
            move = clock.advance(timedelta(seconds=body.advance_seconds))
    except ClockBackwards:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"code": "clock_backwards"})
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    return ClockMoveResponse(previous=iso_utc(move.previous), now=iso_utc(move.now))
