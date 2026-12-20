"""The runner liveness probe — ``GET /api/health``.

A dependency-free readiness signal, answerable before any store read. It also names the host's hub-minted id, so a
browser holding several candidate origins can tell which one answers as this host; the hub's own origin alone may read
the answer cross-origin."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request, Response

from winter_fleet import __version__
from winter_fleet.runner.hub.host_identity import ICurrentHostIdentity
from winter_fleet.runner.public_origins import HubOrigin
from winter_fleet.wire.base import WireModel

router = APIRouter(prefix="/api", tags=["meta"])


class HealthResponse(WireModel):
    """The wire shape of a liveness answer."""

    status: str
    service: str
    version: str
    #: The hub-minted host id, ``None`` until the host's first answered report.
    host_id: str | None


@router.get("/health", response_model=HealthResponse)
@inject_sync
def health(
    request: Request,
    response: Response,
    hub_origin: FromDishka[HubOrigin],
    host_identity: FromDishka[ICurrentHostIdentity],
) -> HealthResponse:
    origin = request.headers.get("origin")
    if hub_origin.admits(origin):
        response.headers["Access-Control-Allow-Origin"] = str(origin)
        response.headers["Vary"] = "Origin"
    identity = host_identity.current()
    return HealthResponse(
        status="ok",
        service="blizzard-runner",
        version=__version__,
        host_id=identity.host_id if identity is not None else None,
    )
