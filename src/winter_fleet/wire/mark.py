"""Mark wire models — the mark a view carries, the tenant's marked graphs and nodes at ``/api/marks/graphs``, and the
icon route's refusal."""

from __future__ import annotations

from typing import Final, Literal

from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails


class MarkView(WireModel):
    """The mark shown for a named thing: its emoji, or the digest its icon is served under at
    ``GET /api/marks/icons/{digest}``. Exactly one is set."""

    emoji: str | None = None
    icon_digest: str | None = None


class GraphMarkView(WireModel):
    """One marked graph."""

    graph_id: str
    mark: MarkView


class NodeMarkView(WireModel):
    """One marked graph node; its id is unique to its graph's mint."""

    node_id: str
    mark: MarkView


class GraphMarksView(WireModel):
    """Every marked graph and node of the tenant, superseded and retired graphs included; an unmarked one is absent."""

    graphs: list[GraphMarkView] = []
    nodes: list[NodeMarkView] = []


MARK_ICON_NOT_FOUND: Final = "urn:blizzard:problem:mark-icon-not-found"

MARK_PROBLEM_TYPES: frozenset[str] = frozenset({MARK_ICON_NOT_FOUND})


class MarkIconNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:mark-icon-not-found"]]):
    """No icon the tenant holds has the digest."""
