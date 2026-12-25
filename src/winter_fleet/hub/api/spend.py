"""Fleet-wide reads spanning every chunk — currently just spend-since.

``GET /api/spend`` sums every usage fact in the requested window into one fleet-wide
total, derived at read time (``bzh:facts-not-status``), never a stored column. The window
is half-open — ``since`` inclusive, optional ``until`` exclusive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import partial

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems_runners
from winter_fleet.hub.api.access import gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.domain.chunk.ports.usage import IReadChunkUsageRepository
from winter_fleet.wire.fleet import FleetSpendView

router = APIRouter(
    prefix="/api", tags=["spend"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


@dto
@dataclass(frozen=True)
class SpendWindow:
    """One ``GET /api/spend`` request's parsed window; a malformed edge is the 422 it names."""

    since: datetime
    until: datetime | None

    @classmethod
    def of(cls, since: str, until: str | None) -> SpendWindow:
        return cls(
            _instant(since, field="since"),
            _instant(until, field="until") if until is not None else None,
        )


def _instant(value: str, *, field: str) -> datetime:
    try:
        return as_utc(datetime.fromisoformat(value))
    except ValueError as exc:
        raise ProblemHTTPException(partial(problems_runners.spend_instant_invalid_problem, field, value)) from exc


@router.get("/spend", response_model=FleetSpendView, dependencies=[Depends(gate(Permission.FLEET_VIEW))])
@inject_sync
def fleet_spend(
    since: str, usage_reads: FromDishka[IReadChunkUsageRepository], project: QueryProject, until: str | None = None
) -> FleetSpendView:
    """The fleet's total usage/cost since ``since`` (an ISO-8601 instant) — summed
    over every usage fact recorded at or after it, across every chunk, or ``?project=``'s
    chunks alone. An optional ``until`` bounds the window's other edge, exclusive."""
    window = SpendWindow.of(since, until)
    usage = usage_reads.usage_total_since(window.since, until=window.until, project=project)
    return FleetSpendView(
        since=since,
        until=until,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_create_tokens=usage.cache_create_tokens,
        cost_usd=usage.cost_usd,
        cost_partial=usage.cost_partial,
        estimated_cost_usd=usage.estimated_cost_usd,
    )
