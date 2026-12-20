"""The runner-local fleet-summary pass-through proxy — ``GET /api/fleet-summary``.

The hub API allows no cross-origin browser read, so this route forwards the read on
the runner's own ``hub_url``. Read-only over its services (``bzh:controller-read-only``),
carrying the runner's hub token as a bearer — no header at all when unenrolled."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies, HubProxy
from winter_fleet.wire.fleet import FleetSummaryView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/fleet-summary", response_model=FleetSummaryView, responses=RELAYED_REFUSALS)
@inject_sync
def get_fleet_summary(proxies: FromDishka[HubProxies]) -> FleetSummaryView:
    """Forward the fleet-summary read to the hub — the layered pass-through."""
    return fleet_summary(proxies.named("fleet-summary"))


def fleet_summary(proxy: HubProxy, *, timeout: float | None = None, severity: str = "error") -> FleetSummaryView:
    upstream = proxy.get("/api/fleet/summary", timeout=timeout, severity=severity)
    return FleetSummaryView.model_validate(upstream.json())
