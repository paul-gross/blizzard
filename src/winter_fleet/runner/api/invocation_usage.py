"""A bounded runner-local read of a chunk's recorded invocation provenance."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.foundation.instants import iso_utc
from winter_fleet.runner.api.wiring import require_bound
from winter_fleet.runner.stores import IRunnerBinding
from winter_fleet.runner.usage.repository import IReadUsageRepository
from winter_fleet.wire.invocation_usage import InvocationUsagePage, InvocationUsageView

router = APIRouter(prefix="/api", tags=["runner"])


@inject_sync
def _require_bound(binding: FromDishka[IRunnerBinding]) -> None:
    """Refuse an unbound store before the route resolves anything over it."""
    require_bound(binding)


@router.get("/chunks/{chunk_id}/usage", response_model=InvocationUsagePage, dependencies=[Depends(_require_bound)])
@inject_sync
def chunk_invocation_usage(
    chunk_id: str,
    usage: FromDishka[IReadUsageRepository],
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> InvocationUsagePage:
    """The runner's own invocation records, not a hub-wide accounting view."""
    rows = usage.invocations_for_chunk(chunk_id, limit=limit, offset=offset)
    return InvocationUsagePage(
        chunk_id=chunk_id,
        items=[
            InvocationUsageView(
                lease_id=row.lease_id,
                chunk_id=row.chunk_id,
                node_id=row.node_id,
                epoch=row.epoch,
                generation=row.generation,
                kind=row.kind,
                harness_id=row.harness_id,
                model=row.model,
                recorded_at=iso_utc(row.recorded_at),
            )
            for row in rows
        ],
        limit=limit,
        offset=offset,
    )
