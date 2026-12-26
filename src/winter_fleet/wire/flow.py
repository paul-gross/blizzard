"""Flow wire bodies — each branch's delivery line, the places its chunks hold in it, and its record."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.flow_place_state import FlowPlaceState
from winter_fleet.foundation.flow_verdict import FlowVerdict
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class FlowFactView(WireModel):
    """One entry of a flow's record."""

    #: The entry's place in the record, newest highest — the ``before`` a record page is read below.
    id: int
    flow_id: str
    submission_id: str
    chunk_id: str
    kind: Annotated[FlowChangeKind | Unrecognized, OPEN]
    at: str
    #: A ``turn-ended`` entry's outcome, or why a ``withdrawn`` one left; ``None`` for every other kind.
    outcome: Annotated[FlowOutcome | Unrecognized, OPEN] | None = None
    #: The revision a ``landed`` entry left its branch at; ``None`` for every other kind.
    revision: str | None = None
    #: A ``turn-ended`` entry's verdict on its submission — it landed, or it was sent back; ``None`` for a turn that
    #: judged nothing (a wait, an interruption, a cut-off, an escalation) and for every other kind.
    verdict: Annotated[FlowVerdict | Unrecognized, OPEN] | None = None
    #: Whether a ``turn-ended`` entry's turn only waited — on checks, or on a merge outside the hub — judging nothing;
    #: ``False`` for every other turn and kind.
    wait: bool = False
    #: Whether a ``turn-ended`` entry sent its submission back as routine rework a later step takes up, such as a
    #: conflict with its base, rather than as a failure; ``False`` for every other turn and kind.
    rework: bool = False


class FlowTurnView(WireModel):
    """The turn a flow has open now."""

    chunk_id: str
    started_at: str


class FlowPlaceView(WireModel):
    """One open submission's place in a flow's line."""

    chunk_id: str
    submission_id: str
    #: Its place in arrival order, counted over the submissions the caller sees.
    arrival: int
    state: Annotated[FlowPlaceState | Unrecognized, OPEN]
    #: Whether the place holds a position in the flow's queue: true for ``next``, ``waiting``, and ``polling``;
    #: false for ``landing``, ``awaiting-merge``, and ``passed-over``. The hub judges it so a reader need not
    #: partition ``state``.
    in_line: bool
    #: One for the submission landing or next, else one plus the eligible submissions ahead of it on the flow.
    position: int
    #: When its next poll is due while it is ``polling``; ``None`` otherwise.
    next_poll_at: str | None = None


class ChunkFlowPlaceView(WireModel):
    """A chunk's place on one flow its open submission holds and has yet to land on: the chunk's places leave out the
    flows it landed on or whose repository was resolved as needing no code."""

    flow_id: str
    resource: str
    #: The flow's repository's current slug and name; ``None`` when the hub holds no record of it.
    repository_slug: str | None = None
    repository_name: str | None = None
    branch: str
    state: Annotated[FlowPlaceState | Unrecognized, OPEN]
    #: Whether the place holds a position in the flow's queue: true for ``next``, ``waiting``, and ``polling``;
    #: false for ``landing``, ``awaiting-merge``, and ``passed-over``. The hub judges it so a reader need not
    #: partition ``state``.
    in_line: bool
    #: One for the chunk landing or next, else one plus the eligible submissions ahead of it on the flow.
    position: int
    #: When its next poll is due while it is ``polling``; ``None`` otherwise.
    next_poll_at: str | None = None


class FlowView(WireModel):
    """One flow: the branch it lands on, the turn open on it, its line in arrival order, and the newest of its
    record."""

    flow_id: str
    resource: str
    repository_id: str
    #: The repository's current slug and name; ``None`` when the hub holds no record of it.
    repository_slug: str | None = None
    repository_name: str | None = None
    branch: str
    #: The turn open on the flow now; ``None`` while none is.
    turn: FlowTurnView | None = None
    line: list[FlowPlaceView] = []
    #: The newest turn whose outcome closed its submission; ``None`` before the first.
    last_verdict: FlowFactView | None = None
    #: The newest ``landed`` entry; ``None`` before the first.
    last_landing: FlowFactView | None = None


class FlowListView(WireModel):
    """The tenant's flows, in resource order."""

    flows: list[FlowView] = []


class FlowRecordPage(WireModel):
    """A newest-first page of a flow's record; ``next_before`` is the ``before`` that fetches the next, ``None`` at
    the end."""

    facts: list[FlowFactView] = []
    next_before: int | None = None


FLOW_NOT_FOUND: Final = "urn:blizzard:problem:flow-not-found"


class FlowNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:flow-not-found"]]):
    """The named flow does not exist in the tenant."""


FLOW_PROBLEM_TYPES: frozenset[str] = frozenset({FLOW_NOT_FOUND})
