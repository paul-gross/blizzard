"""Flow routes — each branch's delivery line as the board reads it: the tenant's flows, one flow, and a flow's record.

Every route reads; nothing here creates, edits, holds, or reorders a flow. The flows are the tenant's, not a
project's: a branch's line is shared by every project landing on it, so a flow belongs to every project that links its
repository — the caller reads one where ``fleet:view`` counts in any of them, and a flow none of them reach answers as
one the tenant does not hold."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.api.access import anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.board_window import BOARD_DONE_WINDOW
from winter_fleet.hub.api.flow_places import fact_view
from winter_fleet.hub.api.locators import flow_not_found, of_flow
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.narrowed_wiring import ViewedLines
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.delivery.flows import FlowOverview
from winter_fleet.wire.flow import FlowListView, FlowRecordPage, FlowView

#: The most facts one record page carries.
MAX_RECORD_LIMIT = 200

router = APIRouter(
    prefix="/api", tags=["flows"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def _overview(flow_id: str, reads: Viewed) -> FlowOverview:
    """The flow ``{flow_id}`` names, with the newest of its record the caller sees; ``404`` when there is none."""
    found = reads.chunk_views.flow_views.flow_overview(flow_id)
    if found is None:
        not_found = flow_not_found(flow_id)
        raise ProblemHTTPException(not_found)
    return found


PathFlow = Annotated[FlowOverview, Depends(_overview)]


@router.get("/flows", response_model=FlowListView, dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))])
@inject_sync
def list_flows(
    reads: Viewed,
    lines: ViewedLines,
    clock: FromDishka[IClock],
    active: Annotated[bool, Query()] = False,
) -> FlowListView:
    """The tenant's flows in resource order, each with its open turn, its line, and the newest of its record — only
    those whose repository a project where ``fleet:view`` counts links, and only those projects' chunks. With
    ``active``, only those with an open submission or a fact in the last 48 hours."""
    since = clock.now() - BOARD_DONE_WINDOW
    flow_views = reads.chunk_views.flow_views
    overviews = flow_views.active_flow_overviews(since=since) if active else flow_views.flow_overviews()
    read = lines.on([o.flow.flow_id for o in overviews])
    return FlowListView(
        flows=[
            read.flow_view(overview)
            for overview in overviews
            if not active or overview.is_active(in_line=read.in_line(overview.flow.flow_id), since=since)
        ]
    )


@router.get(
    "/flows/{flow_id}", response_model=FlowView, dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_flow))]
)
def get_flow(overview: PathFlow, lines: ViewedLines) -> FlowView:
    """One flow with its open turn, its line, and the newest of its record: 200, or 404 for one the tenant does not
    hold."""
    return lines.around([overview.flow.flow_id]).flow_view(overview)


@router.get(
    "/flows/{flow_id}/record",
    response_model=FlowRecordPage,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_flow))],
)
def get_flow_record(
    overview: PathFlow,
    reads: Viewed,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_RECORD_LIMIT)] = 50,
) -> FlowRecordPage:
    """The flow's record newest first, keyset-paged on ``id``: pass the page's ``next_before`` as ``before`` for the
    next. 404 for a flow the tenant does not hold."""
    rows = reads.chunk_views.flow_views.record_page(overview.flow.flow_id, before=before, limit=limit + 1)
    page = rows[:limit]
    return FlowRecordPage(
        facts=[fact_view(fact) for fact in page], next_before=page[-1].id if len(rows) > limit else None
    )
