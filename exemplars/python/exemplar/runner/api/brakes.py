"""A runner's brakes — ``GET /runners/{runner_id}/api/brakes``, whether that runner's own brake or the hub's holds it.

It is a runner-scoped route: its lane binds the runner the path names, and the request resolves its services from that
runner's child, so the port it takes reads that runner's store and no other's."""

# exemplar: bzh:dependency-injection, bzh:narrow-seams — a runner route names the one port it reads through
# ``FromDishka``, resolved from its runner's child, and builds none.

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.runner.throttle.pause import IReadPauseRepository
from winter_fleet.wire.base import WireModel

router = APIRouter(prefix="/api")


class BrakesView(WireModel):
    local_paused: bool
    hub_paused: bool


@router.get("/brakes", response_model=BrakesView)
@inject_sync
def read_runner_brakes(pause: FromDishka[IReadPauseRepository]) -> BrakesView:
    """Whether the runner's own brake, and the hub's brake last mirrored for it, hold it."""
    return BrakesView(local_paused=pause.local_paused(), hub_paused=pause.hub_paused())
