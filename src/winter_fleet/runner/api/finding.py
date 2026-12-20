"""``GET /api/leases/{lease_id}/findings`` and its ``/{finding_id}`` sibling — the
findings the accepted, minted garden proposals behind a worker's chunk's work items answer.
Lease-scoped and token-authorized, then forwarded to the hub as the runner
principal (``bzh:pluggable-seams``)."""

from __future__ import annotations

from urllib.parse import quote

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from winter_fleet.runner.api.lease_scope import authorize_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.wire.finding import FindingView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/leases/{lease_id}/findings", response_model=list[FindingView], responses=RELAYED_REFUSALS)
@inject_sync
def list_findings(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
) -> list[FindingView]:
    """Forward this lease's chunk's answered-findings read to the hub; its refusals pass through verbatim."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    upstream = proxies.named("finding").get(f"/api/fleet/chunks/{lease.chunk_id}/findings", chunk_id=lease.chunk_id)
    return [FindingView.model_validate(item) for item in upstream.json()]


@router.get("/leases/{lease_id}/findings/{finding_id}", response_model=FindingView, responses=RELAYED_REFUSALS)
@inject_sync
def get_finding(
    lease_id: str,
    finding_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
) -> FindingView:
    """Forward one finding of this lease's chunk's answered set to the hub; its refusals pass through verbatim."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    upstream = proxies.named("finding").get(
        f"/api/fleet/chunks/{lease.chunk_id}/findings/{quote(finding_id, safe='')}",
        chunk_id=lease.chunk_id,
        finding_id=finding_id,
    )
    return FindingView.model_validate(upstream.json())
