"""A run's identity — the routine, scope, and mode a work item's run executes under, and the
cadence errand that minted it, if one did. This seam resolves it from a chunk's first work ref,
to its ``work_item_runs`` row."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import Chunk, ErrandMark
from winter_fleet.hub.domain.kernel.transactions import Transaction


@domain_model
@dataclass(frozen=True)
class RunContext:
    routine_name: str
    scope_slug: str
    mode: str
    project_id: str  # the routine's project
    errand: ErrandMark | None = None  # None for a hand-started run


# --- Repository seams (I-prefix, read/write split — bzh:repository-split) ----


class IReadRunContextRepository(Protocol):
    """Read-only run-context access."""

    def for_chunk(self, chunk: Chunk) -> RunContext | None:
        """Resolve ``chunk``'s run context through its first work ref
        (:attr:`~winter_fleet.hub.domain.chunk.model.Chunk.work_refs`\\ ``[0]``) — a :class:`WorkRef`
        looked up in ``work_items``, whose ``work_item_id`` is then looked up in
        ``work_item_runs``. ``None`` when ``chunk`` names no work ref, or when its work
        item has no ``work_item_runs`` row."""
        ...


class IWriteRunContextRepository(IReadRunContextRepository, Protocol):
    """Adds the run-context writes."""

    def record(self, work_item_id: str, context: RunContext, *, transaction: Transaction | None = None) -> None:
        """Record ``context`` as ``work_item_id``'s run identity; joins ``transaction`` when given, else opens its
        own write."""
        ...
