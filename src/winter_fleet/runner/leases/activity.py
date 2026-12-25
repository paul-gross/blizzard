"""Lease staleness and derived lease state (``bzh:domain-core``).

The one owner of "when does a live worker read as stalled" — two copies of that
predicate would let one reader say ``running`` while another reaps the same lease. Also
holds the read model, which derives state from facts at read time
(``bzh:facts-not-status``). Stdlib and seam Protocols only."""

from __future__ import annotations

from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.leases import LeaseClosureReason, LeaseDisplayStatus, LeaseLiveness, LeaseState
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.repository import EnvBinding, IReadEnvironmentRepository, group_bindings_by_chunk
from winter_fleet.runner.leases.asks import IReadAskRepository
from winter_fleet.runner.leases.elicitation import IReadElicitationRepository
from winter_fleet.runner.leases.escalations import ParkedEscalation
from winter_fleet.runner.leases.execution_observation import WarnedStall
from winter_fleet.runner.leases.git_commit_declaration import DeclaredLeaseCommit, IReadGitCommitDeclarationRepository
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository, LeaseLivenessFacts
from winter_fleet.runner.leases.model import ClosedLease, Lease
from winter_fleet.runner.leases.overload import IReadOverloadRepository, backing_off_facts
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.transactions import IRunnerReadUnits, RunnerReadTransaction

#: The default hung cutoff, deliberately **conservative**: it must outlast a healthy worker's longest tool call.
DEFAULT_HUNG_AFTER_SECONDS = 3600

#: How long an observably alive worker may go without substantive progress before one warning.
DEFAULT_NO_PROGRESS_AFTER_SECONDS = 900

#: How often each live lease's current execution is observed through its harness.
EXECUTION_OBSERVATION_INTERVAL = timedelta(seconds=60)

#: A **list-length affordance**, not a retention policy.
RECENT_LEASE_LIMIT = 20


def is_healthy_closure(reason: str | None) -> bool:
    """Whether a stored closure ``reason`` is the node-step completing and the chunk moving on — only ``transitioned``;
    a store-only or absent reason is not."""
    return reason == LeaseClosureReason.TRANSITIONED.value


@domain_model
@dataclass(frozen=True)
class Liveness:
    """A lease's staleness baseline: the newest of its heartbeat, its spawn, its current
    generation's execution evidence, and its mint.

    ``max`` over all of them rather than a chain, so a worker respawned into an old lease
    reads fresh for **every** spawn generation, not just the first."""

    last_activity: datetime

    @classmethod
    def of(
        cls,
        lease: Lease,
        *,
        heartbeat: datetime | None,
        spawn: datetime | None,
        evidence: datetime | None = None,
    ) -> Liveness:
        """The baseline from the lease's mint and its already-read activity facts. ``None``
        is a meaningful value for any fact — a lease that has never beaten, never spawned, or
        was never positively observed — and leaves the mint (or another fact) as the baseline.
        ``evidence`` must already be the current generation's own
        (:meth:`~winter_fleet.runner.leases.liveness.LeaseLivenessFacts.current_evidence`)."""
        facts = (heartbeat, spawn, evidence)
        return cls(max([as_utc(lease.created_at), *(as_utc(fact) for fact in facts if fact is not None)]))

    @classmethod
    def of_facts(cls, lease: Lease, facts: LeaseLivenessFacts | None) -> Liveness:
        """:meth:`of` over one lease's bulk-read facts, ``None`` when it has none yet."""
        if facts is None:
            return cls.of(lease, heartbeat=None, spawn=None)
        return cls.of(
            lease, heartbeat=facts.latest_heartbeat, spawn=facts.latest_spawn, evidence=facts.current_evidence()
        )

    def stale(self, now: datetime, *, threshold: timedelta) -> bool:
        """True iff the baseline is older than ``threshold`` as of ``now``."""
        return now - as_utc(self.last_activity) > threshold


# --- No-progress warning ---------------------------------------------------


def progress_anchor(*, spawn: datetime, heartbeat: datetime | None, progress: datetime | None) -> datetime:
    """When the current execution last made substantive progress: the newest of its generation's
    spawn, the lease's heartbeats (a completed tool), and a harness-reported ``progress``. Liveness
    evidence never moves it."""
    return max(as_utc(fact) for fact in (spawn, heartbeat, progress) if fact is not None)


def warns_no_progress(
    *,
    alive: bool,
    generation: int,
    anchor: datetime,
    warned: WarnedStall | None,
    now: datetime,
    threshold: timedelta,
) -> bool:
    """Whether this observation raises the no-progress warning: the worker is observably alive and
    its progress anchor is older than ``threshold``, and no warning has already fired on this same
    stall — the same generation and the same anchor. A stall warns once; only progress moving the
    anchor re-arms it."""
    if not alive or now - as_utc(anchor) <= threshold:
        return False
    return warned is None or warned.generation != generation or as_utc(warned.anchor_at) != as_utc(anchor)


# --- Derived lease state — the panel's read model ----------------


def lease_liveness(state: LeaseState) -> LeaseLiveness:
    """Whether a lease with this ``state`` has ended: an exited worker's exit is its done declaration, and a closed
    lease is over. Every other state is still live."""
    return LeaseLiveness.ENDED if state in ("exited", "closed") else LeaseLiveness.LIVE


def lease_display_status(state: LeaseState, *, takeover: bool, escalated: bool, asking: bool) -> LeaseDisplayStatus:
    """What the panel shows for a lease of a chunk with these open human facts.

    An open takeover outranks everything (a human is in the session *now*), then an
    escalation (blocked on a human), then an open ask (waiting on one), then the lease's
    own ``state``. Pure — the chunk's facts are read once by the caller."""
    if takeover:
        return LeaseDisplayStatus.HUMAN_IN_SESSION
    if escalated:
        return LeaseDisplayStatus.NEEDS_HUMAN
    if asking:
        return LeaseDisplayStatus.WAITING_ASK
    return LeaseDisplayStatus(state)


@domain_model
@dataclass(frozen=True)
class ChunkHumanFacts:
    """The chunks that currently carry an open takeover, escalation, or ask."""

    takeover: frozenset[str] = frozenset()
    escalated: frozenset[str] = frozenset()
    asking: frozenset[str] = frozenset()

    def of_chunk(self, chunk_id: str) -> OpenHumanFacts:
        return OpenHumanFacts(
            takeover=chunk_id in self.takeover, escalated=chunk_id in self.escalated, asking=chunk_id in self.asking
        )


@domain_model
@dataclass(frozen=True)
class OpenHumanFacts:
    """Whether one chunk has an open takeover, escalation, or ask."""

    takeover: bool = False
    escalated: bool = False
    asking: bool = False

    def display_status(self, state: LeaseState) -> LeaseDisplayStatus:
        return lease_display_status(state, takeover=self.takeover, escalated=self.escalated, asking=self.asking)


NO_HUMAN_FACTS = OpenHumanFacts()


@domain_model
@dataclass(frozen=True)
class LeaseStamps:
    """What a lease's worker recorded about itself: the newest spawn's ``harness_version`` and
    its declared commits, newest per ``(environment_id, repo)``."""

    harness_version: str | None = None
    host_settings_revision: int | None = None
    runner_settings_revision: int | None = None
    git_commits: tuple[DeclaredLeaseCommit, ...] = ()


NO_STAMPS = LeaseStamps()


@domain_model
@dataclass(frozen=True)
class LeaseActivity:
    """An active lease with the facts its state derives from, plus its binding — the panel's read model.

    A closed lease is a :class:`ClosedLeaseActivity` instead, so it cannot carry liveness facts."""

    lease: Lease
    parked: bool
    alive: bool
    stale: bool
    #: The hung cutoff ``stale`` was judged with.
    stale_after: timedelta
    backing_off: bool = False
    environment_id: str | None = None
    workdir: str | None = None
    last_heartbeat_at: datetime | None = None
    human: OpenHumanFacts = NO_HUMAN_FACTS
    #: The chunk's project, as the hub names it; ``None`` until a binding of the chunk names one.
    project_id: str | None = None
    stamps: LeaseStamps = NO_STAMPS
    shell_phase: str | None = None

    @classmethod
    def of(
        cls,
        lease: Lease,
        *,
        facts: LeaseLivenessFacts | None,
        parked_ids: Container[str],
        backing_off: Container[str],
        bindings: Sequence[EnvBinding],
        alive: bool,
        now: datetime,
        stale_after: timedelta,
        human: OpenHumanFacts = NO_HUMAN_FACTS,
        project_id: str | None = None,
        stamps: LeaseStamps = NO_STAMPS,
        shell_phase: str | None = None,
    ) -> LeaseActivity:
        """Assemble ``lease``'s activity from facts already read: its liveness facts (``None``
        when it has none yet), the parked and backing-off lease ids, its chunk's held bindings,
        and whether its process probes alive."""
        heartbeat = facts.latest_heartbeat if facts is not None else None
        liveness = Liveness.of_facts(lease, facts)
        binding = bindings[0] if bindings else None
        return cls(
            lease=lease,
            parked=lease.lease_id in parked_ids,
            alive=alive,
            stale=liveness.stale(now, threshold=stale_after),
            stale_after=stale_after,
            backing_off=lease.lease_id in backing_off,
            environment_id=binding.environment_id if binding else None,
            workdir=binding.workdir if binding else None,
            last_heartbeat_at=heartbeat,
            human=human,
            project_id=project_id,
            stamps=stamps,
            shell_phase=shell_phase,
        )

    @property
    def state(self) -> LeaseState:
        """The lease's state, derived from the resolved facts — pure, no store, no I/O."""
        return self._derive_state()

    @property
    def liveness(self) -> LeaseLiveness:
        return lease_liveness(self.state)

    @property
    def display_status(self) -> LeaseDisplayStatus:
        return self.human.display_status(self.state)

    def _derive_state(self) -> LeaseState:
        """Apply the state precedence — a plain method, so mutation testing reaches it.

        ``parked`` outranks ``stale`` because parking stops the stall clock; ``backing-off``
        ranks below ``parked`` but above ``spawning``, or its exited worker misreads as ``exited``."""
        if self.parked:
            return "parked"
        if self.backing_off:
            return "backing-off"
        if self.shell_phase == "running":
            return "stale" if self.stale else "running"
        if self.shell_phase in ("submitted", "denied", "route_ended"):
            return "exited"
        if self.lease.pid is None or self.lease.session_id is None:
            return "spawning"
        if not self.alive:
            return "exited"
        if self.stale:
            return "stale"
        return "running"


@domain_model
@dataclass(frozen=True)
class ClosedLeaseActivity:
    """A closed lease and its closure fact — no liveness facts, no binding (long released)."""

    lease: Lease
    closed_at: datetime
    closure_reason: str
    #: The hung cutoff in force for the list this entry is part of.
    stale_after: timedelta
    human: OpenHumanFacts = NO_HUMAN_FACTS
    #: The chunk's project, read off its retained (released) bindings; ``None`` when none named one.
    project_id: str | None = None
    stamps: LeaseStamps = NO_STAMPS

    @property
    def state(self) -> LeaseState:
        return "closed"

    @property
    def liveness(self) -> LeaseLiveness:
        return lease_liveness(self.state)

    @property
    def display_status(self) -> LeaseDisplayStatus:
        return self.human.display_status(self.state)

    @property
    def closure_healthy(self) -> bool:
        """Whether the closure was the node-step completing and the chunk moving on."""
        return is_healthy_closure(self.closure_reason)


class IProcessProbe(Protocol):
    """The one process-liveness read this service needs.

    The domain declares the seam it needs (``bzh:dependency-inversion``), satisfied
    structurally — no shared base class."""

    def is_alive(self, pid: int, process_start_time: str) -> bool: ...


class IOpenTakeoverChunks(Protocol):
    """The one takeover read the lease display needs."""

    def open_takeover_chunk_ids(self, *, transaction: RunnerReadTransaction | None = None) -> set[str]: ...


class IOpenEscalations(Protocol):
    """The one escalation read the lease display needs."""

    def open_escalations(self, *, transaction: RunnerReadTransaction | None = None) -> list[ParkedEscalation]: ...


class LocalLeaseService:
    """Derive every active lease's state at read time — the panel's list.

    A status the store never stores. Spans leases, asks (parked) and environments
    (bindings). Each list takes every store read its states derive from inside one read-only unit
    (``bzh:pass-reads-one-snapshot``); the hung cutoff, a host setting, is read before it opens."""

    def __init__(
        self,
        clock: IClock,
        process: IProcessProbe,
        *,
        lease_record: IReadChunkLeaseRepository,
        liveness: IReadLeaseLivenessRepository,
        asks: IReadAskRepository,
        environments: IReadEnvironmentRepository,
        overload: IReadOverloadRepository,
        elicitations: IReadElicitationRepository,
        git_commits: IReadGitCommitDeclarationRepository,
        takeovers: IOpenTakeoverChunks,
        escalations: IOpenEscalations,
        reads: IRunnerReadUnits,
        stale_after: Callable[[], timedelta],
        recent_limit: int = RECENT_LEASE_LIMIT,
    ) -> None:
        self._reads = reads
        self._lease_record = lease_record
        self._liveness = liveness
        self._asks = asks
        self._environments = environments
        self._overload = overload
        self._elicitations = elicitations
        self._git_commits = git_commits
        self._takeovers = takeovers
        self._escalations = escalations
        self._clock = clock
        self._process = process
        self._stale_after = stale_after
        self._recent_limit = recent_limit

    def list_active(self) -> list[LeaseActivity]:
        """Every active lease, joined with its binding and derived state."""
        stale_after = self._stale_after()
        with self._reads.read() as tx:
            leases = self._lease_record.list_active_leases(transaction=tx)
            return self._active(leases, self._stamps([lease.lease_id for lease in leases], tx), stale_after, tx)

    def list_recent(self) -> list[LeaseActivity | ClosedLeaseActivity]:
        """Active leases, then the most recently closed — the panel's list.

        Every active lease first — unbounded, so a long-running agent is never crowded
        out — then up to ``recent_limit`` closed leases, newest first."""
        stale_after = self._stale_after()
        with self._reads.read() as tx:
            leases = self._lease_record.list_active_leases(transaction=tx)
            records = self._lease_record.list_closed_leases(self._recent_limit, transaction=tx)
            stamps = self._stamps([*(lease.lease_id for lease in leases), *(r.lease.lease_id for r in records)], tx)
            return [*self._active(leases, stamps, stale_after, tx), *self._closed(records, stamps, stale_after, tx)]

    def list_for_chunk(self, chunk_id: str) -> list[LeaseActivity | ClosedLeaseActivity]:
        """Every lease of ``chunk_id``, open or closed, oldest mint first.

        No ``recent_limit``: the chunk bounds the read — its node-steps and their retries."""
        stale_after = self._stale_after()
        with self._reads.read() as tx:
            entries = self._lease_record.chunk_leases(chunk_id, transaction=tx)
            opened = [entry for entry in entries if isinstance(entry, Lease)]
            closed = [entry for entry in entries if isinstance(entry, ClosedLease)]
            order = [entry.lease_id if isinstance(entry, Lease) else entry.lease.lease_id for entry in entries]
            stamps = self._stamps(order, tx)
            activities = [
                *self._active(opened, stamps, stale_after, tx),
                *self._closed(closed, stamps, stale_after, tx),
            ]
        by_id: dict[str, LeaseActivity | ClosedLeaseActivity] = {
            activity.lease.lease_id: activity for activity in activities
        }
        return [by_id[lease_id] for lease_id in order]

    def _stamps(self, lease_ids: list[str], tx: RunnerReadTransaction) -> dict[str, LeaseStamps]:
        """Each lease's :class:`LeaseStamps` — one grouped read of each, never per lease."""
        versions = self._liveness.latest_spawn_harness_versions(lease_ids, transaction=tx)
        settings = self._liveness.latest_spawn_settings(lease_ids, transaction=tx)
        commits = self._git_commits.git_commit_declarations_for_leases(lease_ids, transaction=tx)
        return {
            lease_id: LeaseStamps(
                harness_version=versions.get(lease_id),
                host_settings_revision=settings[lease_id].host_revision if lease_id in settings else None,
                runner_settings_revision=settings[lease_id].runner_revision if lease_id in settings else None,
                git_commits=tuple(commits.get(lease_id, ())),
            )
            for lease_id in set(versions) | set(settings) | set(commits)
        }

    def _active(
        self,
        leases: Sequence[Lease],
        stamps: Mapping[str, LeaseStamps],
        stale_after: timedelta,
        tx: RunnerReadTransaction,
    ) -> list[LeaseActivity]:
        """``leases``' activity: the reported heartbeat and the staleness baseline share one bulk
        :meth:`~IReadLeaseLivenessRepository.liveness_facts` read; bindings come from one
        :meth:`~IReadEnvironmentRepository.held_bindings` read — no per-lease reads."""
        now = self._clock.now()
        human = self._human_facts(tx)
        parked = self._asks.parked_lease_ids(transaction=tx)
        backing_off = backing_off_facts(self._overload, self._liveness, self._elicitations, transaction=tx)
        facts_by_lease = self._liveness.liveness_facts([lease.lease_id for lease in leases], transaction=tx)
        shells = self._lease_record.shell_phases(
            [lease.lease_id for lease in leases if lease.pid is None], transaction=tx
        )
        bindings_by_chunk = group_bindings_by_chunk(self._environments.held_bindings(transaction=tx))
        projects = self._environments.chunk_project_ids(sorted({lease.chunk_id for lease in leases}), transaction=tx)
        return [
            LeaseActivity.of(
                lease,
                facts=facts_by_lease.get(lease.lease_id),
                parked_ids=parked,
                backing_off=backing_off,
                bindings=bindings_by_chunk.get(lease.chunk_id, []),
                alive=self._is_alive(lease),
                now=now,
                stale_after=stale_after,
                human=human.of_chunk(lease.chunk_id),
                project_id=projects.get(lease.chunk_id),
                stamps=stamps.get(lease.lease_id, NO_STAMPS),
                shell_phase=shells.get(lease.lease_id),
            )
            for lease in leases
        ]

    def _closed(
        self,
        records: Sequence[ClosedLease],
        stamps: Mapping[str, LeaseStamps],
        stale_after: timedelta,
        tx: RunnerReadTransaction,
    ) -> list[ClosedLeaseActivity]:
        """``records``' activity — no probe, no heartbeat read.

        A closed lease's pid may have been reused, so a pid read here would be actively
        misleading. Bindings are already released; their retained rows still name the chunk's project."""
        human = self._human_facts(tx)
        projects = self._environments.chunk_project_ids(
            sorted({record.lease.chunk_id for record in records}), transaction=tx
        )
        return [
            ClosedLeaseActivity(
                lease=record.lease,
                closed_at=record.closed_at,
                closure_reason=record.reason,
                stale_after=stale_after,
                human=human.of_chunk(record.lease.chunk_id),
                project_id=projects.get(record.lease.chunk_id),
                stamps=stamps.get(record.lease.lease_id, NO_STAMPS),
            )
            for record in records
        ]

    def _human_facts(self, tx: RunnerReadTransaction) -> ChunkHumanFacts:
        """The open takeover, escalation, and ask chunks — one bulk read each, never per lease."""
        return ChunkHumanFacts(
            takeover=frozenset(self._takeovers.open_takeover_chunk_ids(transaction=tx)),
            escalated=frozenset(e.chunk_id for e in self._escalations.open_escalations(transaction=tx)),
            asking=frozenset(a.chunk_id for a in self._asks.open_asks(transaction=tx)),
        )

    def _is_alive(self, lease: Lease) -> bool:
        if lease.pid is None:
            return False  # spawning — `LeaseActivity.state` short-circuits before this matters
        return self._process.is_alive(lease.pid, lease.process_start_time or "")
