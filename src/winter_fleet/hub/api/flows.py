"""Flow routes — each branch's delivery line as the board reads it: the tenant's flows, one flow, and a flow's record.

Every route reads; nothing here creates, edits, holds, or reorders a flow. The flows are the tenant's, not a
project's: a branch's line is shared by every project landing on it, so a flow belongs to every project that links its
repository — the caller reads one where ``fleet:view`` counts in any of them, and a flow none of them reach answers as
one the tenant does not hold."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.api import problems_chunks
from winter_fleet.hub.api.access import Access, RequestAccess, gate, of_flow
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.board_window import BOARD_DONE_WINDOW
from winter_fleet.hub.api.flow_places import FlowLineReads, fact_view
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.reach import AllProjects, Project
from winter_fleet.hub.domain.delivery.flows import FlowOverview
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowViews
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.wire.flow import FlowListView, FlowRecordPage, FlowView

#: The most facts one record page carries.
MAX_RECORD_LIMIT = 200

router = APIRouter(
    prefix="/api", tags=["flows"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)

_VIEW = Depends(gate(Permission.FLEET_VIEW, at=of_flow))


def _viewable_repositories(access: Access, links: IReadProjectLinks) -> AllProjects | frozenset[str]:
    """The repositories some project where ``fleet:view`` counts links — every one when it counts across the tenant."""
    where = access.where(Permission.FLEET_VIEW)
    if isinstance(where, AllProjects):
        return where
    linked = links.repositories_of_projects(sorted(where))
    return frozenset(link.repository_id for project_links in linked.values() for link in project_links)


@inject_sync
def _overview(
    flow_id: str, flow_views: FromDishka[IReadFlowViews], links: FromDishka[IReadProjectLinks], access: RequestAccess
) -> FlowOverview:
    """The flow ``{flow_id}`` names; ``404`` when the tenant holds none by that id, or when no project the caller
    reaches links its repository; ``403`` naming a project that does when ``fleet:view`` counts in none of them."""
    not_found = partial(problems_chunks.flow_not_found_problem, f"unknown flow {flow_id}")
    found = flow_views.flow_overview(flow_id)
    if found is None:
        raise ProblemHTTPException(not_found)
    if isinstance(access.where(Permission.FLEET_VIEW), AllProjects):
        return found
    reached = links.repositories_of_projects(access.reached())
    linking = sorted(
        project_id
        for project_id, project_links in reached.items()
        if any(link.repository_id == found.flow.repository_id for link in project_links)
    )
    if not any(access.allows(Permission.FLEET_VIEW, Project(project_id)) for project_id in linking):
        if not linking:
            raise access.refusing(ProblemHTTPException(not_found), Permission.FLEET_VIEW)
        access.require(Permission.FLEET_VIEW, Project(linking[0]), not_found=not_found)
    return found


PathFlow = Annotated[FlowOverview, Depends(_overview)]


@router.get("/flows", response_model=FlowListView, dependencies=[_VIEW])
@inject_sync
def list_flows(
    flow_views: FromDishka[IReadFlowViews],
    reads: FromDishka[FlowLineReads],
    clock: FromDishka[IClock],
    links: FromDishka[IReadProjectLinks],
    access: RequestAccess,
    active: Annotated[bool, Query()] = False,
) -> FlowListView:
    """The tenant's flows in resource order, each with its open turn, its line, and the newest of its record — only
    those whose repository a project where ``fleet:view`` counts links. With ``active``, only those with an open
    submission or a fact in the last 48 hours."""
    since = clock.now() - BOARD_DONE_WINDOW
    viewable = _viewable_repositories(access, links)
    overviews = [
        overview
        for overview in (flow_views.active_flow_overviews(since=since) if active else flow_views.flow_overviews())
        if isinstance(viewable, AllProjects) or overview.flow.repository_id in viewable
    ]
    read = reads.on([o.flow.flow_id for o in overviews])
    return FlowListView(
        flows=[
            read.flow_view(overview)
            for overview in overviews
            if not active or overview.is_active(in_line=read.in_line(overview.flow.flow_id), since=since)
        ]
    )


@router.get("/flows/{flow_id}", response_model=FlowView, dependencies=[_VIEW])
@inject_sync
def get_flow(overview: PathFlow, reads: FromDishka[FlowLineReads]) -> FlowView:
    """One flow with its open turn, its line, and the newest of its record: 200, or 404 for one the tenant does not
    hold."""
    return reads.around([overview.flow.flow_id]).flow_view(overview)


@router.get("/flows/{flow_id}/record", response_model=FlowRecordPage, dependencies=[_VIEW])
@inject_sync
def get_flow_record(
    overview: PathFlow,
    flow_views: FromDishka[IReadFlowViews],
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_RECORD_LIMIT)] = 50,
) -> FlowRecordPage:
    """The flow's record newest first, keyset-paged on ``id``: pass the page's ``next_before`` as ``before`` for the
    next. 404 for a flow the tenant does not hold."""
    rows = flow_views.record_page(overview.flow.flow_id, before=before, limit=limit + 1)
    page = rows[:limit]
    return FlowRecordPage(
        facts=[fact_view(fact) for fact in page], next_before=page[-1].id if len(rows) > limit else None
    )
