"""``winter runner chunk asks`` — a worker's read of every question asked on its own chunk,
with the answers people gave.

Lease-scoped and token-authorized, then forwarded to the hub as the runner principal.
``503`` unwired, ``404`` unknown/closed lease, ``403`` bad token, ``502`` on a failed
forward; authorization resolves before the hub is consulted. The projection from the hub's
questions to worker rows is this route's own."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from winter_fleet.runner.api.lease_scope import authorize_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.wire.chunk_asks import ChunkAsksSource, ChunkAskView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/leases/{lease_id}/asks", response_model=list[ChunkAskView], responses=RELAYED_REFUSALS)
@inject_sync
def get_chunk_asks(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    proxies: FromDishka[HubProxies],
) -> list[ChunkAskView]:
    """Every question asked on the worker's own chunk, oldest-first — open, answered, and
    restart-superseded alike."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    upstream = proxies.named("asks").get(f"/api/fleet/chunks/{lease.chunk_id}", chunk_id=lease.chunk_id)
    return rows(ChunkAsksSource.model_validate(upstream.json()))


def _node_names(source: ChunkAsksSource) -> dict[str, str]:
    """Node id -> name, from every id/name pair the payload carries."""
    pairs: list[tuple[str | None, str | None]] = [(source.current_node_id, source.current_node_name)]
    for t in source.history:
        pairs += [(t.from_node_id, t.from_node_name), (t.to_node_id, t.to_node_name)]
    for m in source.migrations:
        pairs += [(m.from_node_id, m.from_node_name), (m.landed_node_id, m.landed_node_name)]
    return {node_id: name for node_id, name in pairs if node_id and name}


def rows(source: ChunkAsksSource) -> list[ChunkAskView]:
    names = _node_names(source)
    return [
        ChunkAskView(
            question_id=q.question_id,
            node=names.get(q.node_id, q.node_id) if q.node_id else None,
            epoch=q.epoch,
            question=q.question,
            options=q.options,
            asked_at=q.asked_at,
            answered=q.answered,
            answer=q.answer,
            answered_by=q.answered_by,
            answered_at=q.answered_at,
        )
        for q in sorted(source.questions, key=lambda q: q.asked_at)
    ]
