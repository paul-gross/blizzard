"""The runner-local work-item proxy — ``GET /api/chunks/{id}/work-items``.

The caller never reaches the work source or its credentials; the pointer is the durable
referent. Hub-authored board paths are anchored to the hub origin for the browser.
Read-only over its services (``bzh:controller-read-only``): a transport failure is a ``502``
and an upstream status passes through verbatim."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from winter_fleet.runner.api.work_ref_links import hub_work_ref_url
from winter_fleet.wire.chunk import WorkItemsView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/chunks/{chunk_id}/work-items", response_model=WorkItemsView, responses=RELAYED_REFUSALS)
@inject_sync
def get_work_items(chunk_id: str, proxies: FromDishka[HubProxies]) -> WorkItemsView:
    """Forward a chunk's work-items read to the hub — the layered pass-through."""
    proxy = proxies.named("work-items")
    upstream = proxy.get(f"/api/fleet/chunks/{chunk_id}/work-items", chunk_id=chunk_id)
    view = WorkItemsView.model_validate(upstream.json())
    for item in view.items:
        item.web_url = hub_work_ref_url(item.source, item.web_url, proxy.config.hub_url)
    return view


# The runner's half of the issue-#55 alias, so both daemons present the same path
# surface. The forward is unconditionally to the canonical `/work-items`.
router.add_api_route(
    "/chunks/{chunk_id}/pm-items",
    get_work_items,
    methods=["GET"],
    response_model=WorkItemsView,
    deprecated=True,
    name="runner_get_pm_items_deprecated_alias",
    summary="Deprecated alias for GET /chunks/{chunk_id}/work-items",
    description=(
        "Deprecated: use `GET /chunks/{chunk_id}/work-items`, which this "
        "path aliases onto the identical handler and returns the identical view."
    ),
)
