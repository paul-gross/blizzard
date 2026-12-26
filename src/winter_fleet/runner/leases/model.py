"""The lease models: a lease at mint, joined with its node context, and joined with its closure fact.

Plain data every lease seam module depends on (``bzh:domain-core``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.identity import SessionReference


@domain_model
@dataclass(frozen=True)
class WorkRefStamp:
    """One work ref as the mint's envelope delivered it; ``label`` is the hub-rendered source-native
    token, ``None`` when no configured source rendered one."""

    source: str
    ref: str
    label: str | None = None


@domain_model
@dataclass(frozen=True)
class NewLease:
    """A node-step lease at mint — before the worker exists."""

    lease_id: str
    chunk_id: str
    graph_id: str
    node_id: str
    node_name: str
    epoch: int
    retries_max: int
    created_at: datetime
    # Session and configuration stamps, from the mint's `lease_context`. `None` means *unknown*.
    session_name: str | None = None
    resolved_model: str | None = None
    resolved_effort: str | None = None
    resolved_compaction_window: str | None = None
    checks_timeout_seconds: int | None = None
    time_limit_seconds: int | None = None
    nudges: int | None = None
    # What the envelope named at mint. `None` means *unknown*, never a value.
    graph_name: str | None = None
    work_refs: tuple[WorkRefStamp, ...] | None = None
    #: Whether the step's agent acts on the hub, as the envelope said at mint.
    acts_on_hub: bool = False


@domain_model
@dataclass(frozen=True)
class NewMint:
    """A lease mint in full — everything that commits with the lease or not at all: its owner
    (``None`` for an escalation-only mint, which chooses none) and the rendered ``lease.minted`` fact bound for
    the hub. Its capability token is the token store's, written beside it in the mint's unit."""

    lease: NewLease
    harness_id: str | None
    fact_kind: str
    fact_payload: str
    shell: bool = False
    shell_route_id: str | None = None


@domain_model
@dataclass(frozen=True)
class ShellSupervisor:
    """The process behind a released shell barrier, fenced against reboot and PID reuse."""

    supervisor_pid: int
    boot_id: str
    start_ticks: int
    incarnation: str


@domain_model
@dataclass(frozen=True)
class ShellAttempt:
    """One journal snapshot for a sweep, including the original route and any released supervisor."""

    phase: str
    route_id: str | None
    supervisor: ShellSupervisor | None


def shell_phase(kinds: set[str], *, pending: bool, closed: bool) -> str | None:
    """Journal order is causal, independent of timestamp ties and clock changes."""
    if "waiting" not in kinds:
        return None
    if closed:
        return "closed"
    if pending:
        return "submitted"
    return next(
        kind for kind in ("submitted", "route_ended", "denied", "running", "admitted", "waiting") if kind in kinds
    )


@domain_model
@dataclass(frozen=True)
class ParkResume:
    """An answered park's resume in full — the question it closes and the rendered ``answer.delivered`` receipt
    bound for the hub. They commit with the woken pid or not at all, and travel as one value so a receipt can
    ride no wake that resumes no park."""

    question_id: str
    fact_kind: str
    fact_payload: str


@domain_model
@dataclass(frozen=True)
class PoolHead:
    """A named session pool's current head. ``resolved_model``/
    ``resolved_effort`` are the head's own **stamps**, not a fresh resolution; ``None``
    on either means *unknown*, never a value."""

    session_id: str
    lease_id: str
    resolved_model: str | None
    resolved_effort: str | None
    harness_id: str
    #: Whether the head was opened by a step that acts on the hub.
    acts_on_hub: bool = False

    @property
    def session(self) -> SessionReference:
        return SessionReference(harness_id=self.harness_id, session_id=self.session_id)


@domain_model
@dataclass(frozen=True)
class Lease:
    """A lease joined with its node context — the loop's per-attempt fact.

    ``pid`` / ``process_start_time`` / ``session_id`` are ``None`` until spawn-return."""

    lease_id: str
    chunk_id: str
    graph_id: str
    node_id: str
    node_name: str
    epoch: int
    retries_max: int
    created_at: datetime
    # Session stamps, read back. `None` means *unknown*, never a value.
    session_name: str | None = None
    resolved_model: str | None = None
    resolved_effort: str | None = None
    resolved_compaction_window: str | None = None
    checks_timeout_seconds: int | None = None
    time_limit_seconds: int | None = None
    nudges: int | None = None
    graph_name: str | None = None
    work_refs: tuple[WorkRefStamp, ...] | None = None
    #: Whether the step's agent acts on the hub, as the envelope said at mint.
    acts_on_hub: bool = False
    pid: int | None = None
    process_start_time: str | None = None
    session_id: str | None = None
    harness_id: str | None = None
    # The owned process group, recorded alongside `pid`, never inferred from it.
    pgid: int | None = None

    @property
    def session(self) -> SessionReference | None:  # ast-grep-ignore: bzh:property-delegates
        """The typed concrete-session identity, absent until spawn-return."""
        if self.session_id is None:
            return None
        if self.harness_id is None:
            raise ValueError(f"lease {self.lease_id} has session_id {self.session_id!r} but no recorded harness_id")
        return SessionReference(harness_id=self.harness_id, session_id=self.session_id)

    def over_time_limit(self, now: datetime) -> bool:
        """Whether the attempt has run past its frozen wall-clock limit, measured from mint."""
        return self.time_limit_seconds is not None and (now - self.created_at).total_seconds() > self.time_limit_seconds


@domain_model
@dataclass(frozen=True)
class ClosedLease:
    """A lease joined with its closure fact — the panel's recent-history read.
    ``reason`` is the closure vocabulary: ``transitioned`` | ``reaped`` | ``failed`` |
    ``escalated`` | ``parked`` | ``released`` | ``owner-unresolvable-mint`` | ``no-acceptable-harness-mint``
    (both zero-budget, minted only to escalate a resume owner or mint selection that failed) |
    ``harness-version-refused`` (a launch a changed harness version refused, escalated unspent) |
    ``scratch-refused`` (a scratch path holding a directory the lease does not own, escalated unspent)."""

    lease: Lease
    reason: str
    closed_at: datetime
