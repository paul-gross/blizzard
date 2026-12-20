"""One leased shell attempt's inputs, in runner terms."""

from dataclasses import dataclass, field

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.provider import WorktreeTarget


@domain_model
@dataclass(frozen=True)
class PlanRequest:
    route_token: str = field(repr=False)
    lease_id: str
    epoch: int
    from_node_id: str


@domain_model
@dataclass(frozen=True)
class Candidate:
    slug: str
    command: str = field(repr=False)
    policy: str
    target: WorktreeTarget | None
    origins: tuple[str, ...]
    repository_name: str | None
    timeout_seconds: int | None = None


@domain_model
@dataclass(frozen=True)
class Plan:
    project_id: str
    candidates: tuple[Candidate, ...]
    timeout_seconds: int
