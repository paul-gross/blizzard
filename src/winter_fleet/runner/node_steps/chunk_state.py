"""A chunk's state as the hub reports it to the runner working its node-steps — its status, route,
pause, epochs, spend, and open gate decision."""

from __future__ import annotations

from dataclasses import dataclass, field

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.spend import SpendFigure
from winter_fleet.foundation.unrecognized import Unrecognized


@domain_model
@dataclass(frozen=True)
class ChunkPause:
    """The chunk's newest pause — who set it and when, an ISO-8601 instant. Carried beside the
    status, never a status of its own."""

    by: str
    set_at: str


@domain_model
@dataclass(frozen=True)
class ChunkSpend:
    """The chunk's usage and cost, summed over recorded invocations and read as the one spend
    figure. Its PARTIAL reading is owned by `src/winter_fleet/hub/domain/chunk/model.py`'s `UsageTotal`."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_create_tokens: int
    cost_usd: float
    cost_partial: bool
    estimated_cost_usd: float | None = None

    @property
    def figure(self) -> SpendFigure:
        return SpendFigure(self.cost_usd, self.estimated_cost_usd, self.cost_partial)

    @classmethod
    def zero(cls) -> ChunkSpend:
        return cls(
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=0.0,
            cost_partial=False,
        )


@domain_model
@dataclass(frozen=True)
class ChunkGate:
    """The chunk's newest gate decision — set once a person decides, and ``transitioned`` once its
    resolving transition is recorded."""

    decision_id: str
    node_id: str
    epoch: int
    resolved_choice: str | None = None
    transitioned: bool = False


@domain_model
@dataclass(frozen=True)
class ChunkState:
    """One chunk's status, the runner its route names, its pause, its latest epoch and its
    operator restarts' epochs (oldest first), its spend, its gate decision, and its project."""

    chunk_id: str
    #: ``Unrecognized`` for a status this build does not know, which satisfies no status test.
    status: ChunkStatus | Unrecognized
    route_runner_id: str | None = None
    route_id: str | None = None
    route_environment_ids: list[str] | None = None
    route_workspace_id: str | None = None
    environments_wanted: int | None = None
    pause: ChunkPause | None = None
    latest_epoch: int | None = None
    restart_epochs: list[int] = field(default_factory=list[int])
    cost: ChunkSpend = field(default_factory=ChunkSpend.zero)
    decision: ChunkGate | None = None
    #: The chunk's project, as the hub names it; ``None`` from a hub that does not say.
    project_id: str | None = None
