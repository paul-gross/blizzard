"""Mark wire models — the mark a view carries, the mark a host or a runner reports of itself and the icon it uploads for
one, the tenant's marked graphs, nodes and ends at ``/api/marks/graphs``, and the icon route's refusal."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal, Self

from pydantic import BaseModel, GetCoreSchemaHandler, ValidationError, model_validator
from pydantic_core import core_schema

from winter_fleet.foundation.roles import dto
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails


class MarkView(WireModel):
    """The mark shown for a named thing: its emoji, or the digest its icon is served under at
    ``GET /api/marks/icons/{digest}``. Exactly one is set."""

    emoji: str | None = None
    icon_digest: str | None = None


class MarkReport(BaseModel):
    """The mark a reporter has now: its emoji, or the hex SHA-256 of its icon's bytes. Both stated as ``null`` says it
    has none."""

    emoji: str | None = None
    icon_digest: str | None = None

    @model_validator(mode="after")
    def _states_a_mark_or_none(self) -> Self:
        if self.emoji is None and self.icon_digest is None and self.model_fields_set != {"emoji", "icon_digest"}:
            raise ValueError("a report of no mark states both members null")
        return self


@dto
@dataclass(frozen=True)
class UnreadableMark:
    """A reported mark of no known shape."""


def _tolerated(value: Any, parse: core_schema.ValidatorFunctionWrapHandler) -> MarkReport | UnreadableMark | None:
    try:
        return parse(value)
    except ValidationError:
        return UnreadableMark()


class ToleratedMark:
    """Reads a reported mark without ever refusing the request carrying it: a value of no known shape reads as
    unreadable. The JSON schema stays the known shape's."""

    def __get_pydantic_core_schema__(self, source: Any, handler: GetCoreSchemaHandler) -> core_schema.CoreSchema:
        return core_schema.no_info_wrap_validator_function(_tolerated, handler.generate_schema(MarkReport | None))


#: Annotate a request's reported mark: ``Annotated[MarkReport | UnreadableMark | None, TOLERATED_MARK]``.
TOLERATED_MARK = ToleratedMark()


class MarkIconUpload(BaseModel):
    """An icon a report was asked for: its media type and its bytes in base64."""

    media_type: str
    data: str


class GraphMarkView(WireModel):
    """One marked graph."""

    graph_id: str
    mark: MarkView


class NodeMarkView(WireModel):
    """One marked graph node; its id is unique to its graph's mint."""

    node_id: str
    mark: MarkView


class EndMarkView(WireModel):
    graph_id: str
    end: str
    mark: MarkView


class GraphMarksView(WireModel):
    """Marked graphs, nodes and ends of the tenant, superseded and retired graphs included."""

    graphs: list[GraphMarkView] = []
    nodes: list[NodeMarkView] = []
    ends: list[EndMarkView] = []


MARK_ICON_NOT_FOUND: Final = "urn:blizzard:problem:mark-icon-not-found"

MARK_PROBLEM_TYPES: frozenset[str] = frozenset({MARK_ICON_NOT_FOUND})


class MarkIconNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:mark-icon-not-found"]]):
    """No icon the tenant holds has the digest."""
