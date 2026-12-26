"""Mark routes — the icon a record's mark names, and which graphs, nodes and ends carry a mark."""

from __future__ import annotations

from functools import partial

from fastapi import APIRouter, Depends, Request, Response

from winter_fleet.auth_core import Permission
from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.access import anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.icon_response import icon_response, icon_responses
from winter_fleet.hub.api.mark_view import mark_view
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.wire.mark import EndMarkView, GraphMarksView, GraphMarkView, NodeMarkView

router = APIRouter(
    prefix="/api/marks", tags=["marks"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)

#: Marks dress the graphs and nodes any chunk read names, so they read wherever ``fleet:view`` counts.
_VIEW = [Depends(gate(Permission.FLEET_VIEW, at=anywhere))]


@router.get("/graphs", response_model=GraphMarksView, dependencies=_VIEW)
def list_graph_marks(reads: Viewed) -> GraphMarksView:
    """Marked graphs by `graph_id`, nodes by `node_id` and ends by `graph_id` and `end`.

    Unpaged: a reader looks marks up by the ids other reads name, a chunk's among them, and those can name any mint
    ever made. The read costs only the marked rows."""
    marked = reads.graphs.marked()
    return GraphMarksView(
        ends=[
            EndMarkView(graph_id=key, end=end, mark=mark_view(mark)) for (key, end), mark in sorted(marked.ends.items())
        ],
        graphs=[GraphMarkView(graph_id=key, mark=mark_view(mark)) for key, mark in sorted(marked.graphs.items())],
        nodes=[NodeMarkView(node_id=key, mark=mark_view(mark)) for key, mark in sorted(marked.nodes.items())],
    )


@router.get(
    "/icons/{digest}",
    response_class=Response,
    dependencies=_VIEW,
    responses=icon_responses("The icon"),
)
def get_mark_icon(digest: str, request: Request, reads: Viewed) -> object:
    """The icon a mark's `icon_digest` names, served with its media type, its digest as the entity tag, and a policy
    that lets no browser run it; 304 when `If-None-Match` names the digest, answered without reading the icon's bytes.
    404 when the tenant holds no such icon."""
    if not reads.icons.holds(digest):
        raise _no_icon(digest)
    served = icon_response(digest, request, lambda: reads.icons.get(digest))
    if served is None:
        raise _no_icon(digest)
    return served


def _no_icon(digest: str) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.mark_icon_not_found_problem, f"unknown icon {digest!r}"))
