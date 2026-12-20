"""The host readiness probe — ``GET /api/ready``.

"Is this daemon fit to serve?" — its store reachable and at the expected schema
revision — beside each runner the host holds, serving or halted. Read-only over its
services (``bzh:controller-read-only``): it never opens the store itself. With no
readiness service wired, the probe reports ``ready=false`` with a detail rather than pretending."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.runner.api.app_roles import ServedRunnerName, ServedRunnerView
from winter_fleet.runner.api.wiring import ServedRunners
from winter_fleet.runner.hub.identity import served_runner_state
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.runner_host import HostRunnerStateView

router = APIRouter(prefix="/api", tags=["meta"])


class ReadinessResponse(WireModel):
    """The wire shape of a readiness reading."""

    ready: bool
    store_reachable: bool
    store_revision: str | None
    expected_revision: str | None
    detail: str
    runners: list[HostRunnerStateView] = []


def _served_view(served: ServedRunnerName, view: ServedRunnerView) -> HostRunnerStateView:
    state, _ = served_runner_state(view.verdict.verdict() if view.verdict is not None else None)
    return HostRunnerStateView(runner_id=served.runner_id, name=served.name, state=state)


@router.get("/ready", response_model=ReadinessResponse)
@inject_sync
def ready(runners: FromDishka[ServedRunners], service: FromDishka[ReadinessService | None]) -> ReadinessResponse:
    held = runners.views()
    listed = [
        *(_served_view(served, view) for served, view in held.served),
        *(HostRunnerStateView(runner_id=r.id, name=r.name, state="halted") for r in held.halted),
    ]
    if service is None:
        return ReadinessResponse(
            ready=False,
            store_reachable=False,
            store_revision=None,
            expected_revision=None,
            detail="readiness service not wired (host-free app)",
            runners=listed,
        )
    r = service.evaluate()
    return ReadinessResponse(
        ready=r.ready,
        store_reachable=r.store_reachable,
        store_revision=r.store_revision,
        expected_revision=r.expected_revision,
        detail=r.detail,
        runners=listed,
    )
