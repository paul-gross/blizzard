"""The lease-liveness repository seam — heartbeat, spawn and execution-evidence facts, REAP's
staleness baseline."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction

__all__ = [
    "ExecutionEvidence",
    "IReadLeaseLivenessRepository",
    "IWriteLeaseLivenessRepository",
    "LeaseLivenessFacts",
    "LeaseLivenessService",
]


@domain_model
@dataclass(frozen=True)
class ExecutionEvidence:
    """The newest ``alive`` evidence a harness reported for a lease, with the generation it was
    observed in — already bounded above by the instant the row was observed."""

    generation: int
    evidence_at: datetime


@domain_model
@dataclass(frozen=True)
class LeaseLivenessFacts:
    """One lease's :meth:`~IReadLeaseLivenessRepository.latest_heartbeat` and
    :meth:`~IReadLeaseLivenessRepository.latest_spawn`, its current spawn generation, and its newest
    execution evidence, read together — :meth:`~IReadLeaseLivenessRepository.liveness_facts`'s own
    per-lease value."""

    latest_heartbeat: datetime | None
    latest_spawn: datetime | None
    generation: int = 0
    latest_evidence: ExecutionEvidence | None = None

    def current_evidence(self) -> datetime | None:
        """The evidence instant that renews this lease, or ``None``: evidence counts only when it was
        observed in the lease's current generation and produced no earlier than that generation's
        spawn. An older generation's evidence renews nothing."""
        evidence = self.latest_evidence
        if evidence is None or self.latest_spawn is None or evidence.generation != self.generation:
            return None
        if as_utc(evidence.evidence_at) < as_utc(self.latest_spawn):
            return None
        return evidence.evidence_at


@domain_model
@dataclass(frozen=True)
class SpawnSettings:
    host_revision: int | None = None
    runner_revision: int | None = None
    transcripts_root: str | None = None


class IReadLeaseLivenessRepository(Protocol):
    """Read-only heartbeat and spawn queries backing the lease-liveness staleness baseline."""

    def latest_heartbeat(self, lease_id: str) -> datetime | None:
        """The lease's most recent heartbeat stamp, or ``None`` if it never beat.

        The primary signal in the staleness baseline; :meth:`latest_spawn` is the fallback."""
        ...

    def latest_spawn(self, lease_id: str) -> datetime | None:
        """When this lease's newest process was spawned, or ``None`` if it never was.

        A lease outlives its processes, so the newest ``lease_spawns`` row is when the running
        worker started."""
        ...

    def liveness_facts(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, LeaseLivenessFacts]:
        """:meth:`latest_heartbeat`, :meth:`latest_spawn` with the generation count, and the newest
        ``alive`` execution evidence whose ``evidence_at`` is no later than its own row's ``observed_at``,
        of the newest generation any such row names, for every id in ``lease_ids`` — in grouped reads
        rather than one round trip per lease (`bzh:bulk-reconstitution`).
        A lease with neither fact is absent from the result, exactly as the singular getters
        would both answer ``None`` for it."""
        ...

    def lease_generations(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, int]:
        """:meth:`lease_generation` for every id in ``lease_ids``, in one grouped read.
        An id with no ``lease_spawns`` row is absent — the caller reads that the same as
        the singular's own ``0``."""
        ...

    def lease_generation(self, lease_id: str) -> int:
        """This lease's current spawn generation — the count of its ``lease_spawns`` rows:
        1 at the initial spawn, incrementing at each resume that calls ``record_spawn``
        again under this lease."""
        ...

    def spawn_settings(self, lease_id: str, generation: int) -> SpawnSettings | None:
        """Provenance of one invocation generation, or None when absent."""
        ...

    def spawn_settings_for(self, keys: Sequence[tuple[str, int]]) -> dict[tuple[str, int], SpawnSettings]:
        """:meth:`spawn_settings` for every ``(lease_id, generation)`` in ``keys``, in one grouped read per batch
        (``bzh:bulk-reconstitution``). A key with no such generation is absent. The rows answered are bounded by the key
        count; the rows read span every generation of each requested lease, which numbering a generation needs."""
        ...

    def latest_spawn_settings(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, SpawnSettings]:
        """Newest generation provenance per lease, in bounded batches."""
        ...

    def latest_spawn_harness_version(self, lease_id: str) -> str | None:
        """The current generation's own recorded ``harness_version`` — the
        newest ``lease_spawns`` row's own stamp, read as recorded and never re-resolved.
        ``None`` when the lease never spawned, or its newest generation recorded no
        version — never a guess at what version is running now."""
        ...

    def latest_spawn_harness_versions(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str | None]:
        """:meth:`latest_spawn_harness_version` for every id in ``lease_ids``, in one grouped
        read per batch (``bzh:bulk-reconstitution``, ``bzh:newest-per-key-read``). An id that
        never spawned is absent; one whose newest generation recorded no version maps to ``None``."""
        ...


class IWriteLeaseLivenessRepository(IReadLeaseLivenessRepository, Protocol):
    """Read-write liveness store — held only by the domain."""

    def record_heartbeat(self, *, lease_id: str, beat_at: datetime) -> None:
        """Append a heartbeat for a lease — a worker tool call fired its hook."""
        ...

    def prune_heartbeats(self, *, now: datetime, retention: timedelta) -> int:
        """Compact heartbeats older than ``retention`` (`retention.heartbeat_days`),
        keeping each lease's newest beat regardless of age — ``max(beat_at)`` per lease is
        unchanged, so :meth:`~IReadLeaseLivenessRepository.latest_heartbeat` answers
        identically before and after. Returns the number of rows pruned."""
        ...

    def record_spawn(
        self,
        lease_id: str,
        *,
        pid: int,
        process_start_time: str,
        spawned_at: datetime,
        session: SessionReference,
        harness_version: str | None = None,
        pgid: int | None = None,
        host_settings_revision: int | None = None,
        runner_settings_revision: int | None = None,
        transcripts_root: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        """Fill a lease's spawn-return facts in one shot: pid, process start time, process
        group, session id — for identity known at spawn time (a fresh mint instead splits
        this across :meth:`record_provisional_spawn`/:meth:`record_identified_spawn`).
        ``pgid`` defaults to ``None`` when the launch's owned group is unknown. ``spawned_at``
        appends the lease's spawn generation, distinguishing this fact from a stale one, and answers that
        generation. Given a ``transaction``, which locks the lease, written on it — where the caller opens the
        generation's transcript segment and resumes an answered park beside it."""
        ...

    def record_provisional_spawn(
        self,
        lease_id: str,
        *,
        pid: int,
        process_start_time: str,
        pgid: int | None,
        spawned_at: datetime,
        harness_id: str,
        host_settings_revision: int | None = None,
        runner_settings_revision: int | None = None,
        transcripts_root: str | None = None,
    ) -> None:
        """Phase one of a two-phase spawn: durable BEFORE identity is known — the
        launched process's pid, start time, and owned group, plus a new ``lease_spawns``
        generation row with no session id yet. The lease's own AUTHORITATIVE
        ``session_id``/``harness_id`` are untouched here; :meth:`record_identified_spawn`
        sets them once identity lands."""
        ...

    def record_identified_spawn(
        self,
        lease_id: str,
        *,
        session: SessionReference,
        identified_at: datetime,
        harness_version: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        """Phase two: fill the open provisional generation's authoritative session
        id — the newest ``lease_spawns`` row for this lease with no ``session_id`` yet —
        and the lease's own ``session_id``/``harness_id``, answering that generation. Given a ``transaction``, which
        locks the lease, written on it — where the caller opens the generation's transcript segment beside it."""
        ...

    def record_identity_failed(self, lease_id: str, *, at: datetime) -> None:
        """A provisional generation's identity never arrived: timeout, a malformed
        reply, or the process exiting first. Marks the newest still-open ``lease_spawns``
        row rather than leaving it ambiguously open forever; the lease's own ``session_id``
        stays ``None`` — this is a record of why, not a new state."""
        ...


class LeaseLivenessService:
    """Composition-root-wired: the liveness store and the clock."""

    def __init__(self, store: IWriteLeaseLivenessRepository, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def record_heartbeat(self, lease: Lease) -> None:
        """Record a lease heartbeat, stamped with the injected clock.

        ``lease`` is already resolved by the caller (``bzh:domain-takes-objects``)."""
        self._store.record_heartbeat(lease_id=lease.lease_id, beat_at=self._clock.now())
