"""When a chunk this runner holds may be released without a lease, or put into binding recovery.

Each rule is judged over :class:`~winter_fleet.runner.leases.chunk_hold.ChunkHoldFacts` read inside the unit, locking
the runner's key, that records the outcome. A shell quarantine refuses every start here: nothing proves the quarantined
shell has stopped using the environment."""

from __future__ import annotations

from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.model import Lease

__all__ = [
    "incomplete_release_allowed",
    "recovery_admissible",
    "release_completion_allowed",
    "throttled_release_allowed",
]


def throttled_release_allowed(facts: ChunkHoldFacts) -> bool:
    """A throttled release starts only where nothing holds the chunk: no takeover, no pending recovery or release,
    no live lease, no pending requeue, no open escalation and no shell quarantine."""
    return (
        not facts.takeover_open
        and not facts.recovery_pending
        and facts.active_lease is None
        and not facts.requeue_pending
        and not facts.escalation_lease_ids
        and not facts.shell_quarantined
    )


def incomplete_release_allowed(facts: ChunkHoldFacts) -> bool:
    """An incomplete-binding release starts whatever escalation or requeue is pending: the binding it releases cannot
    carry either out. A takeover, a pending recovery or release, a live lease or a shell quarantine still refuses it."""
    return (
        not facts.takeover_open
        and not facts.recovery_pending
        and facts.active_lease is None
        and not facts.shell_quarantined
    )


def release_completion_allowed(facts: ChunkHoldFacts) -> bool:
    """A pending release completes as a mismatch handoff, keeping its bindings, only where nothing else holds the
    chunk. The pending release is the intent being completed, so recovery pending is not judged, and neither is a shell
    quarantine."""
    return (
        not facts.takeover_open
        and facts.active_lease is None
        and not facts.requeue_pending
        and not facts.escalation_lease_ids
    )


def recovery_admissible(facts: ChunkHoldFacts, observed: Lease) -> bool:
    """A binding recovery is admitted for ``observed`` only while it is still the chunk's live lease, unchanged, with
    no unforwarded ask, and the chunk has no takeover, pending recovery or release, pending requeue or shell
    quarantine."""
    return (
        not facts.takeover_open
        and not facts.recovery_pending
        and facts.active_lease == observed
        and not facts.requeue_pending
        and not facts.ask_unparked
        and not facts.shell_quarantined
    )
