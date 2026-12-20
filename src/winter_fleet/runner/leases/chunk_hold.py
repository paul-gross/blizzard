"""The chunk-hold seam — the facts a decision about a chunk this runner holds reads inside a unit locking the runner's
key, so it records its outcome without interleaving.

The store reports :class:`ChunkHoldFacts`; the domain owns every combination of them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.transactions import LockedRunnerTransaction

__all__ = ["ChunkHoldFacts", "IReadChunkHolds"]


@domain_model
@dataclass(frozen=True)
class ChunkHoldFacts:
    """What one chunk's hold looks like inside a unit locking the runner's key."""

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


class IReadChunkHolds(Protocol):
    """Reads a chunk's hold inside a unit locking the runner's key."""

    def hold_facts(self, chunk_id: str, *, transaction: LockedRunnerTransaction) -> ChunkHoldFacts:
        """``chunk_id``'s :class:`ChunkHoldFacts`, every field read on ``transaction``, which must lock the bound
        runner's key."""
        ...
