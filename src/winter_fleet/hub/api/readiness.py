"""The hub readiness probe — ``GET /api/ready``: is this daemon fit to serve, its store reachable and
at the expected schema revision?

A read-only edge (``bzh:controller-read-only``): it calls the wired :class:`ReadinessService` and maps
the domain :class:`Readiness` to a response model, never opening the store itself. With no readiness
service wired, the probe reports ``ready=false`` with a detail rather than pretending."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.wire.base import WireModel

router = APIRouter(prefix="/api", tags=["meta"])


class ReadinessResponse(WireModel):
    """The wire shape of a readiness reading."""

    ready: bool
    store_reachable: bool
    store_revision: str | None
    expected_revision: str | None
    detail: str


@router.get("/ready", response_model=ReadinessResponse)
@inject_sync
def ready(service: FromDishka[ReadinessService | None]) -> ReadinessResponse:
    if service is None:
        return ReadinessResponse(
            ready=False,
            store_reachable=False,
            store_revision=None,
            expected_revision=None,
            detail="readiness service not wired (store-free app)",
        )
    r = service.evaluate()
    return ReadinessResponse(
        ready=r.ready,
        store_reachable=r.store_reachable,
        store_revision=r.store_revision,
        expected_revision=r.expected_revision,
        detail=r.detail,
    )
