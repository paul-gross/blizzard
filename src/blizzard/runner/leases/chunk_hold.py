"""The chunk-hold seam — one write transaction, locked on the runner's identity row, in which a decision about a
chunk this runner holds reads its facts and records its outcome without interleaving.

The store reports :class:`ChunkHoldFacts`; the domain owns every combination of them."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from blizzard.foundation.roles import domain_model
from blizzard.runner.leases.model import Lease

__all__ = ["ChunkHoldFacts", "ITakeoverUnit", "IWriteChunkHoldUnits", "TakeoverUnitMisuse"]


class TakeoverUnitMisuse(RuntimeError):
    """A takeover unit was handed to a statement it was not minted for — another runner store's unit, or a unit whose
    block has ended. A programming error: no caller catches it, and the statement writes nothing."""


class ITakeoverUnit(Protocol):
    """The opaque token of an open takeover-locked unit. A repository method that takes one runs on the unit's
    transaction; the domain only passes it through, and the adapter alone knows what it carries."""


@domain_model
@dataclass(frozen=True)
class ChunkHoldFacts:
    """What one chunk's hold looks like inside a takeover-locked unit."""

    takeover_open: bool
    #: A binding recovery or release intent with no completion.
    recovery_pending: bool
    #: The chunk's live lease.
    active_lease: Lease | None
    #: A requeue mark no later lease mint has consumed.
    requeue_pending: bool
    #: The leases whose escalation closures are live and unresolved.
    escalation_lease_ids: frozenset[str]
    binding_held: bool
    #: The active lease's newest ask has no park fact.
    ask_unparked: bool
    #: A lease of the chunk closed with its shell cleanup unproven.
    shell_quarantined: bool


class IWriteChunkHoldUnits(Protocol):
    """Opens a takeover-locked unit and reads a chunk's hold inside it — held only by the domain."""

    def locked_takeover(self) -> AbstractContextManager[ITakeoverUnit]:
        """One write transaction whose first statement locks the bound runner's identity row: takeover opens, asks,
        requeues, releases and recovery admissions on this runner serialize on it. Commits when the block leaves
        cleanly; rolls back when it raises."""
        ...

    def hold_facts(self, chunk_id: str, *, unit: ITakeoverUnit) -> ChunkHoldFacts:
        """``chunk_id``'s :class:`ChunkHoldFacts`, every field read on ``unit``'s transaction."""
        ...
