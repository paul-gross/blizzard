"""``GET /api/leases/{lease_id}/scopes`` — the deployment's scope vocabulary, lease-token-authorized
and forwarded to the hub as the runner principal, narrowed to the lease's chunk's project."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request

from blizzard.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from blizzard.runner.api.lease_scope import authorize_lease
from blizzard.runner.api.lease_token import presented_lease_token
from blizzard.runner.auth.tokens import IReadTokenRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository
from blizzard.wire.scope import ScopeView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/leases/{lease_id}/scopes", response_model=list[ScopeView], responses=RELAYED_REFUSALS)
@inject_sync
def list_scopes(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
) -> list[ScopeView]:
    """Forward this lease's scope-list read to the hub — the layered pass-through. The
    lease authorizes the caller and names its chunk, so the hub answers that chunk's project's
    scopes; a hub that predates projects ignores the chunk and answers every scope."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    upstream = proxies.named("scope").get("/api/fleet/scopes", lease_id=lease_id, params={"chunk_id": lease.chunk_id})
    return [ScopeView.model_validate(item) for item in upstream.json()]
