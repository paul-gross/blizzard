"""The lease usage read — ``GET /api/leases/{lease_id}/usage``.

The usage facts one lease recorded, oldest first, each an invocation's own figures. **404**
means no lease with this id, ever; a closed lease stays readable. Read-only over its stores
(``bzh:controller-read-only``)."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.foundation.instants import iso_utc
from winter_fleet.runner.api.lease_scope import read_lease
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.usage.repository import IReadUsageRepository
from winter_fleet.wire.runner_status import LeaseUsageResponse, UsageFactView

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/leases/{lease_id}/usage", response_model=LeaseUsageResponse)
@inject_sync
def get_lease_usage(
    lease_id: str,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    usage: FromDishka[IReadUsageRepository],
) -> LeaseUsageResponse:
    """The usage facts ``lease_id`` recorded — 404 iff no such lease."""
    lease = read_lease(lease_id, lease_record)
    facts = usage.lease_usage_facts(lease.lease_id)
    return LeaseUsageResponse(
        lease_id=lease.lease_id,
        items=[
            UsageFactView(
                kind=fact.kind,
                generation=fact.generation,
                node_id=fact.node_id,
                epoch=fact.epoch,
                model=fact.model,
                harness_id=fact.harness_id,
                input_tokens=fact.input_tokens,
                output_tokens=fact.output_tokens,
                cache_read_tokens=fact.cache_read_tokens,
                cache_create_tokens=fact.cache_create_tokens,
                cost_usd=fact.cost_usd,
                estimated_cost_usd=fact.estimated_cost_usd,
                recorded_at=iso_utc(fact.recorded_at),
            )
            for fact in facts
        ],
    )
