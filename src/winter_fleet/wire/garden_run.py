"""A garden routine run's own read views — the run list and one run's own delta."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class DeliveredSetView(BaseModel):
    finding_set_id: str
    revisions: dict[str, str]
    measurement: str | None
    #: How many `add` facts this delivery recorded; `0` when it recorded none.
    added_count: int
    #: How many `observed` facts this delivery recorded; `0` when it recorded none.
    observed_count: int
    #: How many `gone` facts this delivery recorded; `0` when it recorded none.
    gone_count: int


class RunEscalationView(BaseModel):
    node_name: str | None
    takeover_command: str
    wrapped_takeover_command: str


class RunCadenceView(WireModel):
    """The cadence errand that minted a run."""

    cadence_id: str
    cadence_slug: str
    cadence_name: str
    chore_id: str
    #: The chore's key; ``None`` once the chore has been removed from the cadence.
    chore_key: str | None = None


class RunRowView(WireModel):
    chunk_id: str
    routine_name: str
    scope_slug: str
    mode: Annotated[RunMode | Unrecognized, OPEN]
    minted_at: str
    outcome: Annotated[ChunkStatus | Unrecognized, OPEN]
    escalation: RunEscalationView | None
    delivered: list[DeliveredSetView]
    #: The cadence errand that minted the run; ``None`` for a hand-started run.
    cadence: RunCadenceView | None = None
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


class AddedFindingView(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    finding_id: str | None = Field(
        description="The finding this add minted, or null when the add is linked to no finding."
    )
    class_: str = Field(alias="class")
    locus: str
    summary: str
    introduced: str | None


class ObservedFindingView(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    finding_id: str
    #: The observed finding's class; null when the id names no known finding.
    class_: str | None = Field(alias="class")
    #: The observed finding's locus; null when the id names no known finding.
    locus: str | None
    #: The observed finding's summary; null when the id names no known finding.
    summary: str | None


class GoneFindingView(BaseModel):
    finding_id: str
    note: str


class DeliveredSetDeltaView(BaseModel):
    finding_set_id: str
    revisions: dict[str, str]
    measurement: str | None
    added: list[AddedFindingView]
    observed: list[ObservedFindingView]
    gone: list[GoneFindingView]


class RunDeltaView(WireModel):
    chunk_id: str
    routine_name: str
    scope_slug: str
    mode: Annotated[RunMode | Unrecognized, OPEN]
    outcome: Annotated[ChunkStatus | Unrecognized, OPEN]
    escalation: RunEscalationView | None
    sets: list[DeliveredSetDeltaView]
    #: The cadence errand that minted the run; ``None`` for a hand-started run.
    cadence: RunCadenceView | None = None
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


RUN_NOT_FOUND: Final = "urn:blizzard:problem:run-not-found"


class RunNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:run-not-found"]]):
    """The named garden run does not exist (in the project, when the request is project-scoped)."""


GARDEN_RUN_PROBLEM_TYPES: frozenset[str] = frozenset({RUN_NOT_FOUND})
