"""``GET /api/leases/{lease_id}/analytics/...`` — a worker's own routine-run read of the
six operator counts/spend summaries over a window it names. Lease-scoped
and token-authorized, then forwarded to the hub as the runner principal. ``since``/``until``
are carried through unvalidated (``bzh:pluggable-seams``)."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Query, Request

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies, HubProxy
from winter_fleet.runner.api.lease_scope import authorize_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.wire.analytics import AnalyticsCountsResponse, AnalyticsSpendResponse

router = APIRouter(prefix="/api", tags=["runner"])

# A single-attempt-sized whole-forward budget (matching HubProxy's own per-attempt bound),
# not the module's larger multi-retry ceiling: an unindexed counts/spend scan
# can legitimately run the whole per-attempt timeout, and retrying it would open a second
# pool connection while the first is still draining. A fast failure (a gateway mid-swap)
# still has budget left over to retry; a genuinely slow scan does not.
ANALYTICS_HUB_TIMEOUT = 15.0


def _window_params(since: str | None, until: str | None, by_name: bool = False) -> dict[str, str]:
    params = {k: v for k, v in {"since": since, "until": until}.items() if v is not None}
    if by_name:
        params["by_name"] = "true"
    return params


def _counts(
    lease: Lease,
    hub: HubProxy,
    suffix: str,
    since: str | None,
    until: str | None,
    by_name: bool = False,
    limit: int | None = None,
) -> AnalyticsCountsResponse:
    params = _window_params(since, until, by_name)
    if limit is not None:
        params["limit"] = str(limit)
    upstream = hub.get(
        f"/api/fleet/chunks/{lease.chunk_id}/analytics/counts/{suffix}",
        params=params,
        chunk_id=lease.chunk_id,
        timeout=ANALYTICS_HUB_TIMEOUT,
    )
    return AnalyticsCountsResponse.model_validate(upstream.json())


def _spend(
    lease: Lease, hub: HubProxy, suffix: str, since: str | None, until: str | None, by_name: bool = False
) -> AnalyticsSpendResponse:
    upstream = hub.get(
        f"/api/fleet/chunks/{lease.chunk_id}/analytics/spend/{suffix}",
        params=_window_params(since, until, by_name),
        chunk_id=lease.chunk_id,
        timeout=ANALYTICS_HUB_TIMEOUT,
    )
    return AnalyticsSpendResponse.model_validate(upstream.json())


@router.get(
    "/leases/{lease_id}/analytics/counts/files", response_model=AnalyticsCountsResponse, responses=RELAYED_REFUSALS
)
@inject_sync
def get_analytics_counts_files(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> AnalyticsCountsResponse:
    """Forward this lease's chunk's counts-by-file read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _counts(lease, proxies.named("analytics"), "files", since, until, limit=limit)


@router.get(
    "/leases/{lease_id}/analytics/counts/skills", response_model=AnalyticsCountsResponse, responses=RELAYED_REFUSALS
)
@inject_sync
def get_analytics_counts_skills(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
) -> AnalyticsCountsResponse:
    """Forward this lease's chunk's counts-by-skill read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _counts(lease, proxies.named("analytics"), "skills", since, until)


@router.get(
    "/leases/{lease_id}/analytics/counts/agent-types",
    response_model=AnalyticsCountsResponse,
    responses=RELAYED_REFUSALS,
)
@inject_sync
def get_analytics_counts_agent_types(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
) -> AnalyticsCountsResponse:
    """Forward this lease's chunk's counts-by-agent-type read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _counts(lease, proxies.named("analytics"), "agent-types", since, until)


@router.get(
    "/leases/{lease_id}/analytics/counts/nodes", response_model=AnalyticsCountsResponse, responses=RELAYED_REFUSALS
)
@inject_sync
def get_analytics_counts_nodes(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsCountsResponse:
    """Forward this lease's chunk's counts-by-node read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _counts(lease, proxies.named("analytics"), "nodes", since, until, by_name)


@router.get(
    "/leases/{lease_id}/analytics/spend/nodes", response_model=AnalyticsSpendResponse, responses=RELAYED_REFUSALS
)
@inject_sync
def get_analytics_spend_nodes(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """Forward this lease's chunk's spend-by-node read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _spend(lease, proxies.named("analytics"), "nodes", since, until, by_name)


@router.get(
    "/leases/{lease_id}/analytics/spend/graphs", response_model=AnalyticsSpendResponse, responses=RELAYED_REFUSALS
)
@inject_sync
def get_analytics_spend_graphs(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
    since: Annotated[str | None, Query()] = None,
    until: Annotated[str | None, Query()] = None,
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """Forward this lease's chunk's spend-by-graph read to the hub over the window."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    return _spend(lease, proxies.named("analytics"), "graphs", since, until, by_name)
