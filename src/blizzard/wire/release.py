"""The release — the holding runner's own mid-graph giving back of a chunk's route.

``POST /api/fleet/chunks/{chunk_id}/release`` answers ``200`` with the ``route_released`` row's id,
``409`` with :class:`ReleaseRefusal`, ``403`` when the caller does not hold the chunk's route or
presents a route token that does not match it, and ``404`` for a chunk the tenant does not hold."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field

from blizzard.foundation.release_refusals import ReleaseRefusalReason
from blizzard.foundation.unrecognized import Unrecognized
from blizzard.wire.base import WireModel
from blizzard.wire.problem import ProblemDetails
from blizzard.wire.vocabulary import OPEN

#: The longest ``reason`` a release accepts.
RELEASE_REASON_MAX_LENGTH = 64


class ReleaseRequest(BaseModel):
    """Give the chunk's route back. ``reason`` is the caller's own, recorded and never interpreted."""

    #: The chunk's epoch as the runner last saw it.
    epoch: int
    #: The chunk's live route capability token, as a completion carries it.
    route_token: str | None = None
    reason: str = Field(min_length=1, max_length=RELEASE_REASON_MAX_LENGTH)


class ThrottleReleaseRequest(BaseModel):
    """Give back exactly the route observed by the throttled holder."""

    epoch: int
    route_id: str
    route_token: str


class IncompleteBindingReleaseRequest(BaseModel):
    """Release a route whose locally held environments cannot reconstruct it."""

    kind: Literal["incomplete-binding"] = "incomplete-binding"
    epoch: int
    route_token: str
    route_id: str
    workspace_id: str
    environment_ids: list[str]
    local_environment_ids: list[str]
    local_workspace_ids: list[str | None]


class ActiveDormantReleaseRequest(BaseModel):
    """Release an observed active route whose local worker is dormant."""

    kind: Literal["active-dormant"]
    epoch: int
    route_id: str
    workspace_id: str
    environment_ids: list[str]


class ReleaseResponse(WireModel):
    """The accepted release: the ``route_released`` row it wrote."""

    chunk_id: str
    released_id: int


class ReleaseRefusal(WireModel):
    """The ``409`` body: the chunk's state refuses the release."""

    chunk_id: str
    reason: Annotated[ReleaseRefusalReason | Unrecognized, OPEN]
    detail: str


class ReleaseProblem(ReleaseRefusal, ProblemDetails[Literal["urn:blizzard:problem:release-refusal"]]):
    """A release refusal with its released discriminator fields."""

    chunk_id: str = Field(deprecated=True)
    reason: Annotated[ReleaseRefusalReason | Unrecognized, OPEN] = Field(deprecated=True)


RELEASE_REFUSAL: Final = "urn:blizzard:problem:release-refusal"


RELEASE_PROBLEM_TYPES: frozenset[str] = frozenset({RELEASE_REFUSAL})
