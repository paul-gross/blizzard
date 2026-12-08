"""The floor-clear endpoints — ``POST /api/host/subscriptions/{slug}/floor/clear`` on the host, and
``POST /api/runner/floor/clear`` on each runner.

A usage limit holds a subscription's floor until its reset passes or a sample shows it open; these let a person open
it sooner. A subscription's floor is shared by every runner spending it, so it is cleared by slug: a runner that
spends one refuses a clear of its own (``409``, naming the slug), and a slug the host does not declare is ``404``."""

from __future__ import annotations

from typing import Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from blizzard.foundation.instants import iso_utc
from blizzard.runner.api.app_roles import HostDeclaredSubscriptions
from blizzard.runner.api.problems import RUNNER_PROBLEM_MEDIA, problem, problem_body, problem_media
from blizzard.runner.api.wiring import not_wired, require_bound
from blizzard.runner.stores import IRunnerBinding
from blizzard.runner.throttle.floor import RunnerFloorClearRefused
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService, SubscriptionFloorClearService
from blizzard.runner.throttle.usage_limits import FloorClear
from blizzard.wire.base import WireModel
from blizzard.wire.floor import RUNNER_SPENDS_SUBSCRIPTION, RunnerSpendsSubscription, RunnerSpendsSubscriptionProblem

host_router = APIRouter(prefix="/api/host/subscriptions/{slug}", tags=["host"])
runner_router = APIRouter(prefix="/api/runner", tags=["runner"])


class FloorClearRequest(BaseModel):
    """Who is opening the floor — recorded on the clear."""

    by: str = "operator"


class FloorClearView(WireModel):
    """The clear just recorded."""

    #: The subscription whose floor was opened; ``None`` for a runner's own.
    slug: str | None
    cleared_at: str
    by: str


_HOST_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "The host declares no such subscription.", "content": RUNNER_PROBLEM_MEDIA}
}
_RUNNER_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {
        "description": "The runner spends a subscription; the detail names its slug, the floor to clear instead.",
        "content": problem_media(RunnerSpendsSubscriptionProblem),
    },
    503: {"description": "The runner's store is bound to no runner id."},
}


@host_router.post("/floor/clear", response_model=FloorClearView, responses=_HOST_RESPONSES)
@inject_sync
def clear_subscription_floor(
    slug: str,
    request_body: FloorClearRequest,
    clears: FromDishka[SubscriptionFloorClearService],
    subscriptions: FromDishka[HostDeclaredSubscriptions],
) -> FloorClearView | JSONResponse:
    """Open a subscription's usage-limit floor now, for every runner spending it.

    A held start goes ahead on its next ask; a limit reported after the clear holds the floor again."""
    if all(declared.slug != slug for declared in subscriptions.current()):
        return problem(status.HTTP_404_NOT_FOUND, "subscription_unknown", f"no subscription {slug} on this host")
    return _view(slug, clears.clear(slug, by=request_body.by))


@runner_router.post("/floor/clear", response_model=FloorClearView, responses=_RUNNER_RESPONSES)
@inject_sync
def clear_runner_floor(
    request: Request,
    request_body: FloorClearRequest,
    binding: FromDishka[IRunnerBinding | None],
    clears: FromDishka[RunnerFloorClearService | None],
) -> FloorClearView | JSONResponse:
    """Open this runner's own usage-limit floor now — only for a runner spending no subscription.

    A runner spending one is refused with ``409`` naming it, since its floor is that subscription's and opens for
    every runner spending it."""
    require_bound(binding)
    if clears is None:
        raise not_wired("runner floor-clear service")
    try:
        clear = clears.clear(by=request_body.by)
    except RunnerFloorClearRefused as exc:
        refusal = RunnerSpendsSubscriptionProblem(
            type=RUNNER_SPENDS_SUBSCRIPTION,
            title="Runner spends a subscription",
            detail=RunnerSpendsSubscription(slug=exc.slug, message=str(exc)),
            instance=request.url.path,
            status=status.HTTP_409_CONFLICT,
        )
        return problem_body(refusal, status.HTTP_409_CONFLICT)
    return _view(None, clear)


def _view(slug: str | None, clear: FloorClear) -> FloorClearView:
    return FloorClearView(slug=slug, cleared_at=iso_utc(clear.cleared_at), by=clear.by)
