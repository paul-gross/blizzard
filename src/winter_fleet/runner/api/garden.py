"""``GET /api/leases/{lease_id}/garden/findings`` and ``.../garden/proposals`` — a
worker's own finding bucket
and open garden-proposal docket. Lease-scoped and token-authorized, then forwarded to
the hub as the runner principal (``bzh:pluggable-seams``)."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Query, Request

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from winter_fleet.runner.api.lease_scope import authorize_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.wire.finding import FindingView
from winter_fleet.wire.garden_proposal import GardenProposalsPageView, GardenProposalView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/leases/{lease_id}/garden/findings", response_model=list[FindingView], responses=RELAYED_REFUSALS)
@inject_sync
def list_garden_findings(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
) -> list[FindingView]:
    """Forward this lease's chunk's finding-bucket read to the hub; its refusals pass through verbatim."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    upstream = proxies.named("garden").get(
        f"/api/fleet/chunks/{lease.chunk_id}/garden/findings", chunk_id=lease.chunk_id
    )
    return [FindingView.model_validate(item) for item in upstream.json()]


@router.get("/leases/{lease_id}/garden/proposals", response_model=list[GardenProposalView], responses=RELAYED_REFUSALS)
@inject_sync
def list_garden_proposals(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    state: Annotated[str, Query()] = "open",
) -> list[GardenProposalView]:
    """Forward this lease's chunk's garden-proposals read to the hub, ``state`` unvalidated;
    its refusals pass through verbatim. Answers the whole docket, not a page: the worker's reconcile
    step compares what it found against every proposal in ``state``, so a window would change what it
    dedups against. Each hub request is bounded by its page; the whole read is that consumer's need."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    hub = proxies.named("garden")
    proposals: list[GardenProposalView] = []
    cursor: str | None = None
    while True:
        params = {"state": state} if cursor is None else {"state": state, "cursor": cursor}
        page = GardenProposalsPageView.model_validate(
            hub.get(
                f"/api/fleet/chunks/{lease.chunk_id}/garden/proposals/page", params=params, chunk_id=lease.chunk_id
            ).json()
        )
        proposals.extend(page.proposals)
        if page.next_cursor is None:
            return proposals
        cursor = page.next_cursor
