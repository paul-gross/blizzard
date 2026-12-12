"""The command snapshot delivered only to the runner holding a shell lease."""

from pydantic import BaseModel, Field

from blizzard.wire.base import WireModel
from blizzard.wire.queue import RepositoryTarget


class PlanRequest(BaseModel):
    route_token: str = Field(repr=False, min_length=1)
    lease_id: str = Field(min_length=1)
    epoch: int
    from_node_id: str


class Candidate(WireModel):
    slug: str
    timeout_seconds: int = Field(gt=0)
    command: str = Field(repr=False, min_length=1)
    policy: str
    target: RepositoryTarget | None
    origins: list[str]
    repository_name: str | None


class Plan(WireModel):
    project_id: str
    candidates: list[Candidate]
    timeout_seconds: int = Field(gt=0)
