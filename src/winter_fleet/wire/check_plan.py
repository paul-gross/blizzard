"""The command snapshot delivered only to the runner holding a shell lease."""

from typing import Annotated

from pydantic import BaseModel, Field

from winter_fleet.foundation.check_definitions import CheckPolicy
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.queue import RepositoryTarget
from winter_fleet.wire.vocabulary import OPEN


class PlanRequest(BaseModel):
    route_token: str = Field(repr=False, min_length=1)
    lease_id: str = Field(min_length=1)
    epoch: int
    from_node_id: str


class Candidate(WireModel):
    slug: str
    timeout_seconds: int = Field(gt=0)
    command: str = Field(repr=False, min_length=1)
    policy: Annotated[CheckPolicy | Unrecognized, OPEN]
    target: RepositoryTarget | None
    origins: list[str]
    repository_name: str | None


class Plan(WireModel):
    project_id: str
    candidates: list[Candidate]
    timeout_seconds: int = Field(gt=0)
