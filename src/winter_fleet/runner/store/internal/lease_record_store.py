"""SQLAlchemy adapter for the lease-record repository seam (package-private).

Mint, closure, and lookups by lease or chunk identity. A closure's transcript segments are the domain's to finalize
in the closure's unit; this adapter writes none."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime

from sqlalchemy import Connection, and_, func

from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.hub.outbound_buffer import SUBMISSION_KINDS
from winter_fleet.runner.leases import closure
from winter_fleet.runner.leases.model import (
    ClosedLease,
    Lease,
    NewLease,
    NewMint,
    ShellAttempt,
    ShellSupervisor,
    shell_phase,
)
from winter_fleet.runner.leases.record import ClosureFact, IWriteLeaseRecordRepository
from winter_fleet.runner.store.internal.base import (
    Unclosed,
    encode_work_refs,
    insert_fact_row,
    insert_outbox_row,
    lease_select,
    row_to_lease,
)
from winter_fleet.runner.store.internal.transactions import (
    connection_for_runner,
    connection_in,
    lease_write_in,
    read_in,
)
from winter_fleet.runner.store.schema import (
    binding_releases,
    lease_closures,
    lease_context,
    leases,
    outbound_buffer,
    shell_attempt_events,
    takeovers,
)
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, RunnerTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "leases"

_log = get_logger("winter_fleet.runner.store")

# Pinned by tests/unit/runner/store/test_pin.py::test_a_rebind_after_a_release_reads_as_held's
# sibling lease cases.
_OPEN_LEASE = Unclosed(leases.c.lease_id, lease_closures.c.lease_id)


class LeaseRecordStore:
    """Read-write lease-identity adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def shell_phase(self, lease_id: str) -> str | None:
        return self.shell_phases([lease_id]).get(lease_id)

    def shell_route_id(self, lease_id: str) -> str | None:
        events = shell_attempt_events
        stmt = self._store.select(events, events.c.route_id).where(
            events.c.lease_id == lease_id, events.c.kind == "waiting"
        )
        rows = self._store.all(stmt)
        return rows[0].route_id if rows else None

    def interrupted_shell_retries(self, chunk_ids: Collection[str]) -> dict[str, tuple[Lease, str]]:
        st = self._store
        events = shell_attempt_events
        newer = leases.alias("newer_shell_attempt")
        retries: dict[str, tuple[Lease, str]] = {}
        for batch in id_batches(list(chunk_ids)):
            stmt = (
                lease_select(st)
                .add_columns(events.c.route_id)
                .join(events, events.c.lease_id == leases.c.lease_id)
                .where(
                    *st.key_predicates(events),
                    leases.c.chunk_id.in_(batch),
                    events.c.kind == "waiting",
                    events.c.route_id.is_not(None),
                    st.exists(
                        lease_closures,
                        lease_closures.c.lease_id == leases.c.lease_id,
                        lease_closures.c.reason.in_((LeaseClosureReason.FAILED, LeaseClosureReason.REAPED)),
                    ),
                    ~st.exists(newer, newer.c.chunk_id == leases.c.chunk_id, newer.c.epoch > leases.c.epoch),
                    ~st.exists(
                        binding_releases,
                        binding_releases.c.chunk_id == leases.c.chunk_id,
                        binding_releases.c.seq > leases.c.seq,
                    ),
                )
            )
            for row in st.all(stmt):
                retries[row.chunk_id] = (row_to_lease(row), row.route_id)
        return retries

    def shell_phases(
        self, lease_ids: Collection[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str]:
        attempts = self.shell_attempts(lease_ids, transaction=transaction)
        return {key: attempt.phase for key, attempt in attempts.items()}

    def shell_attempts(
        self, lease_ids: Collection[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, ShellAttempt]:
        """Each lease's shell attempt, its events, closures, and pending submissions read from one snapshot."""
        with read_in(self._store, transaction, "shell_attempts") as conn:
            return self._shell_attempts(conn, lease_ids)

    def _shell_attempts(self, conn: Connection, lease_ids: Collection[str]) -> dict[str, ShellAttempt]:
        events = shell_attempt_events
        routes: dict[str, str] = {}
        supervisors: dict[str, ShellSupervisor] = {}
        kinds: dict[str, set[str]] = {}
        for batch in id_batches(list(lease_ids)):
            stmt = self._store.select(events).where(events.c.lease_id.in_(batch))
            for row in conn.execute(stmt):
                kinds.setdefault(row.lease_id, set()).add(row.kind)
                if row.kind == "waiting":
                    routes[row.lease_id] = row.route_id
                elif row.kind == "running" and row.incarnation:
                    supervisors[row.lease_id] = ShellSupervisor(
                        row.supervisor_pid, row.boot_id, row.start_ticks, row.incarnation
                    )
        if not kinds:
            return {}
        closed = self._closed_lease_ids(conn, kinds)
        pending: set[str] = set()
        for batch in id_batches(list(kinds)):
            pending_stmt = self._store.select(outbound_buffer, outbound_buffer.c.lease_id).where(
                outbound_buffer.c.lease_id.in_(batch),
                outbound_buffer.c.acked_at.is_(None),
                outbound_buffer.c.kind.in_(SUBMISSION_KINDS),
            )
            pending.update(str(row.lease_id) for row in conn.execute(pending_stmt))
        attempts: dict[str, ShellAttempt] = {}
        for lease_id, recorded in kinds.items():
            phase = shell_phase(recorded, pending=lease_id in pending, closed=lease_id in closed)
            if phase is not None:
                attempts[lease_id] = ShellAttempt(phase, routes.get(lease_id), supervisors.get(lease_id))
        return attempts

    def list_active_leases(self, *, transaction: RunnerReadTransaction | None = None) -> list[Lease]:
        stmt = lease_select(self._store).where(_OPEN_LEASE.clause(self._store))
        with connection_in(self._store, transaction, "list_active_leases") as conn:
            return [row_to_lease(r) for r in conn.execute(stmt)]

    def active_lease_chunk_ids(self) -> set[str]:
        stmt = self._store.select(leases, leases.c.chunk_id).where(_OPEN_LEASE.clause(self._store)).distinct()
        return {str(r.chunk_id) for r in self._store.all(stmt)}

    def active_lease_for_chunk(self, chunk_id: str) -> Lease | None:
        stmt = (
            lease_select(self._store)
            .where(leases.c.chunk_id == chunk_id)
            .where(_OPEN_LEASE.clause(self._store))
            .order_by(leases.c.created_at.desc())
            .limit(1)
        )
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def active_lease(self, lease_id: str) -> Lease | None:
        stmt = lease_select(self._store).where(leases.c.lease_id == lease_id).where(_OPEN_LEASE.clause(self._store))
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def latest_lease_for_chunk(self, chunk_id: str) -> Lease | None:
        stmt = lease_select(self._store).where(leases.c.chunk_id == chunk_id).order_by(leases.c.epoch.desc()).limit(1)
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def latest_lease_with_session_for_chunk(self, chunk_id: str) -> Lease | None:
        stmt = (
            lease_select(self._store)
            .where(leases.c.chunk_id == chunk_id)
            .where(leases.c.session_id.is_not(None))
            .order_by(leases.c.created_at.desc(), leases.c.lease_id.desc())
            .limit(1)
        )
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def lease(self, lease_id: str) -> Lease | None:
        stmt = lease_select(self._store).where(leases.c.lease_id == lease_id)
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def leases_for(self, lease_ids: Collection[str]) -> dict[str, Lease]:
        return self._leases_by_id(lease_ids, open_only=False)

    def active_leases_for(self, lease_ids: Collection[str]) -> dict[str, Lease]:
        return self._leases_by_id(lease_ids, open_only=True)

    def _leases_by_id(self, lease_ids: Collection[str], *, open_only: bool) -> dict[str, Lease]:
        keys = sorted(set(lease_ids))
        result: dict[str, Lease] = {}
        if not keys:
            return result
        with self._store.connect() as conn:
            for batch in id_batches(keys):
                stmt = lease_select(self._store).where(leases.c.lease_id.in_(batch))
                if open_only:
                    stmt = stmt.where(_OPEN_LEASE.clause(self._store))
                for row in conn.execute(stmt):
                    lease = row_to_lease(row)
                    result[lease.lease_id] = lease
        return result

    def closed_lease_ids(
        self, lease_ids: Collection[str], *, transaction: RunnerReadTransaction | None = None
    ) -> set[str]:
        with read_in(self._store, transaction, "closed_lease_ids") as conn:
            return self._closed_lease_ids(conn, lease_ids)

    def _closed_lease_ids(self, conn: Connection, lease_ids: Collection[str]) -> set[str]:
        result: set[str] = set()
        for batch in id_batches(list(lease_ids)):
            stmt = self._store.select(lease_closures, lease_closures.c.lease_id).where(
                lease_closures.c.lease_id.in_(batch)
            )
            result.update(str(row.lease_id) for row in conn.execute(stmt))
        return result

    def closure_reason(self, lease_id: str) -> str | None:
        stmt = (
            self._store.select(lease_closures, lease_closures.c.reason)
            .where(lease_closures.c.lease_id == lease_id)
            .order_by(lease_closures.c.id)
            .limit(1)
        )
        rows = self._store.all(stmt)
        return str(rows[0].reason) if rows else None

    def list_closed_leases(self, limit: int, *, transaction: RunnerReadTransaction | None = None) -> list[ClosedLease]:
        stmt = (
            lease_select(self._store)
            .add_columns(lease_closures.c.reason, lease_closures.c.closed_at)
            .join(lease_closures, lease_closures.c.lease_id == leases.c.lease_id)
            .where(*self._store.key_predicates(lease_closures))
            .order_by(lease_closures.c.closed_at.desc())
            .limit(limit)
        )
        with connection_in(self._store, transaction, "list_closed_leases") as conn:
            return [
                ClosedLease(lease=row_to_lease(r), reason=str(r.reason), closed_at=r.closed_at)
                for r in conn.execute(stmt)
            ]

    def chunk_leases(
        self, chunk_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> list[Lease | ClosedLease]:
        open_stmt = (
            lease_select(self._store).where(leases.c.chunk_id == chunk_id).where(_OPEN_LEASE.clause(self._store))
        )
        closed_stmt = (
            lease_select(self._store)
            .add_columns(lease_closures.c.reason, lease_closures.c.closed_at)
            .join(lease_closures, lease_closures.c.lease_id == leases.c.lease_id)
            .where(*self._store.key_predicates(lease_closures))
            .where(leases.c.chunk_id == chunk_id)
        )
        with read_in(self._store, transaction, "chunk_leases") as conn:
            opened: list[Lease | ClosedLease] = [row_to_lease(r) for r in conn.execute(open_stmt)]
            closed: list[Lease | ClosedLease] = [
                ClosedLease(lease=row_to_lease(r), reason=str(r.reason), closed_at=r.closed_at)
                for r in conn.execute(closed_stmt)
            ]

        def minted(entry: Lease | ClosedLease) -> tuple[datetime, int]:
            lease = entry.lease if isinstance(entry, ClosedLease) else entry
            return (as_utc(lease.created_at), lease.epoch)

        return sorted([*opened, *closed], key=minted)

    def attempt_count(self, chunk_id: str, node_id: str) -> int:
        # A superseded, released or mint-only lease is not a failed attempt: counting it would carry
        # the node toward exhaustion and escalate the very chunk the operator is rescuing or let go.
        st = self._store
        unspent = st.select(lease_closures, lease_closures.c.lease_id).where(
            lease_closures.c.reason.in_(sorted(closure.UNSPENT_REASONS))
        )
        # A visit ends when its node-step completes: the newest completed-step closure at this node is the
        # boundary, and only leases minted after it (by epoch, never wall clock) belong to the current visit.
        at_node = st.select(lease_context, lease_context.c.lease_id).where(
            lease_context.c.chunk_id == chunk_id, lease_context.c.node_id == node_id
        )
        completed = st.select(lease_closures, lease_closures.c.lease_id).where(
            lease_closures.c.reason.in_(sorted(closure.COMPLETED_STEP_REASONS)),
            lease_closures.c.lease_id.in_(at_node),
        )
        visit_boundary = (
            st.select(leases, func.coalesce(func.max(leases.c.epoch), 0))
            .where(leases.c.lease_id.in_(completed))
            .scalar_subquery()
        )
        in_visit = st.select(leases, leases.c.lease_id).where(
            leases.c.lease_id.in_(at_node), leases.c.epoch > visit_boundary
        )
        stmt = (
            st.select(lease_context, func.count())
            .where(and_(lease_context.c.chunk_id == chunk_id, lease_context.c.node_id == node_id))
            .where(lease_context.c.lease_id.in_(in_visit))
            .where(lease_context.c.lease_id.not_in(unspent))
        )
        with self._store.connect() as conn:
            return int(conn.execute(stmt).scalar_one())

    def latest_epoch(self, chunk_id: str, *, transaction: RunnerReadTransaction | None = None) -> int:
        return self._latest_epochs([chunk_id], transaction).get(chunk_id, 0)

    def latest_epochs(self, chunk_ids: Iterable[str]) -> dict[str, int]:
        return self._latest_epochs(chunk_ids, None)

    def _latest_epochs(self, chunk_ids: Iterable[str], transaction: RunnerReadTransaction | None) -> dict[str, int]:
        keys = sorted(set(chunk_ids))
        if not keys:
            return {}
        st = self._store
        result: dict[str, int] = {}
        with connection_in(st, transaction, "latest_epochs") as conn:
            for batch in id_batches(keys):
                # A forced takeover's fence bump mints no local lease, so it is folded
                # in here alongside the lease-minted epochs.
                for table, epoch in ((leases, leases.c.epoch), (takeovers, takeovers.c.fence_epoch)):
                    stmt = (
                        st.select(table, table.c.chunk_id, func.max(epoch).label("latest"))
                        .where(table.c.chunk_id.in_(batch))
                        .group_by(table.c.chunk_id)
                    )
                    for row in conn.execute(stmt):
                        if row.latest is not None:
                            chunk_id = str(row.chunk_id)
                            result[chunk_id] = max(result.get(chunk_id, 0), int(row.latest))
        return result

    def has_lease_in_binding_tenure(self, chunk_id: str, bound_at: datetime) -> bool:
        return chunk_id in self.leases_in_binding_tenure({chunk_id: bound_at})

    def leases_in_binding_tenure(self, bounds: Mapping[str, datetime]) -> set[str]:
        keys = sorted(bounds)
        if not keys:
            return set()
        st = self._store
        result: set[str] = set()
        with st.connect() as conn:
            for batch in id_batches(keys):
                # A release's epoch floor is recorded in the release transaction, so it orders
                # old and new tenures even when all their timestamps are identical.
                floors = (
                    st.select(
                        binding_releases,
                        binding_releases.c.chunk_id,
                        func.max(binding_releases.c.lease_epoch_floor).label("floor"),
                    )
                    .where(binding_releases.c.chunk_id.in_(batch))
                    .group_by(binding_releases.c.chunk_id)
                    .subquery()
                )
                # Each chunk's newest mint above its floor is what its caller-supplied bound is compared against.
                stmt = (
                    st.select(leases, leases.c.chunk_id, func.max(leases.c.created_at).label("newest"))
                    .outerjoin(floors, floors.c.chunk_id == leases.c.chunk_id)
                    .where(leases.c.chunk_id.in_(batch))
                    .where(leases.c.epoch > func.coalesce(floors.c.floor, 0))
                    .group_by(leases.c.chunk_id)
                )
                for row in conn.execute(stmt):
                    chunk_id = str(row.chunk_id)
                    if as_utc(row.newest) >= as_utc(bounds[chunk_id]):
                        result.add(chunk_id)
        return result

    def lease_ids_for_chunk(self, chunk_id: str) -> list[str]:
        stmt = self._store.select(leases, leases.c.lease_id).where(leases.c.chunk_id == chunk_id)
        return [str(r.lease_id) for r in self._store.all(stmt)]

    # --- writes -------------------------------------------------------------

    def record_shell_running(
        self, lease_id: str, *, supervisor_pid: int, boot_id: str, start_ticks: int, incarnation: str, at: datetime
    ) -> None:
        events = shell_attempt_events
        with self._store.begin() as conn:
            admitted = self._store.select(events).where(
                events.c.lease_id == lease_id,
                events.c.kind == "admitted",
                ~self._store.exists(lease_closures, lease_closures.c.lease_id == lease_id),
            )
            if conn.execute(admitted).first() is None:
                raise ValueError("Shell start requires an open, admitted lease")
            conn.execute(
                self._store.insert(events).values(
                    lease_id=lease_id,
                    kind="running",
                    at=at,
                    supervisor_pid=supervisor_pid,
                    boot_id=boot_id,
                    start_ticks=start_ticks,
                    incarnation=incarnation,
                )
            )

    def record_shell_submitted(self, lease_id: str, *, at: datetime, transaction: LockedRunnerTransaction) -> None:
        events = shell_attempt_events.c
        waiting = self._store.select(shell_attempt_events).where(events.lease_id == lease_id, events.kind == "waiting")
        with lease_write_in(self._store, transaction, lease_id, "record_shell_submitted") as conn:
            if conn.execute(waiting).first() is not None:
                conn.execute(
                    self._store.insert(shell_attempt_events).values(lease_id=lease_id, kind="submitted", at=at)
                )

    def record_shell_disposition(
        self, lease_id: str, *, disposition: str, at: datetime, transaction: LockedRunnerTransaction
    ) -> None:
        with lease_write_in(self._store, transaction, lease_id, "record_shell_disposition") as conn:
            conn.execute(self._store.insert(shell_attempt_events).values(lease_id=lease_id, kind=disposition, at=at))

    def record_mint(self, mint: NewMint, *, transaction: LockedRunnerTransaction | None = None) -> int:
        # The lease, its mint owner and its `lease.minted` fact commit together or not at all: no `kill -9` can
        # leave a lease missing the owner a retry relies on.
        lease = mint.lease
        with self._mint_connection(transaction) as conn:
            self._insert_lease(conn, lease)
            if mint.shell:
                conn.execute(
                    self._store.insert(shell_attempt_events).values(
                        lease_id=lease.lease_id, kind="waiting", at=lease.created_at, route_id=mint.shell_route_id
                    )
                )
            if mint.harness_id is not None:
                conn.execute(
                    self._store.update(leases)
                    .where(leases.c.lease_id == lease.lease_id)
                    .values(harness_id=mint.harness_id)
                )
            seq = insert_outbox_row(
                self._store,
                conn,
                outbound_buffer,
                kind=mint.fact_kind,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                payload=mint.fact_payload,
                created_at=lease.created_at,
            )
        _log.info(
            "lease minted", lease_id=lease.lease_id, chunk_id=lease.chunk_id, node=lease.node_name, epoch=lease.epoch
        )
        return seq

    def _mint_connection(self, transaction: LockedRunnerTransaction | None) -> AbstractContextManager[Connection]:
        if transaction is None:
            return self._store.begin("record_mint")
        return nullcontext(connection_for_runner(self._store, transaction))

    def _insert_lease(self, conn: Connection, lease: NewLease) -> None:
        insert_fact_row(
            self._store,
            conn,
            leases,
            lease_id=lease.lease_id,
            chunk_id=lease.chunk_id,
            epoch=lease.epoch,
            created_at=lease.created_at,
            acts_on_hub=lease.acts_on_hub,
        )
        conn.execute(
            self._store.insert(lease_context).values(
                lease_id=lease.lease_id,
                chunk_id=lease.chunk_id,
                graph_id=lease.graph_id,
                node_id=lease.node_id,
                node_name=lease.node_name,
                retries_max=lease.retries_max,
                checks_timeout_seconds=lease.checks_timeout_seconds,
                time_limit_seconds=lease.time_limit_seconds,
                nudges=lease.nudges,
                session_name=lease.session_name,
                resolved_model=lease.resolved_model,
                resolved_effort=lease.resolved_effort,
                resolved_compaction_window=lease.resolved_compaction_window,
                graph_name=lease.graph_name,
                work_refs=encode_work_refs(lease.work_refs),
                recorded_at=lease.created_at,
            )
        )

    def record_closure(
        self,
        *,
        lease_id: str,
        chunk_id: str,
        node_id: str,
        reason: str,
        closed_at: datetime,
        facts: Sequence[ClosureFact] = (),
        escalation_cause: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> list[int]:
        # The closure and every fact it carries land in ONE transaction, so a `kill -9` can
        # neither surface a fact for a closure that never happened nor drop one.
        seqs: list[int] = []
        with lease_write_in(self._store, transaction, lease_id, "record_closure") as conn:
            conn.execute(
                self._store.insert(lease_closures).values(
                    lease_id=lease_id,
                    chunk_id=chunk_id,
                    node_id=node_id,
                    reason=reason,
                    closed_at=closed_at,
                    escalation_cause=escalation_cause,
                )
            )
            for fact in facts:
                seqs.append(
                    insert_outbox_row(
                        self._store,
                        conn,
                        outbound_buffer,
                        kind=fact.kind,
                        chunk_id=chunk_id,
                        lease_id=lease_id,
                        payload=fact.payload,
                        created_at=closed_at,
                    )
                )
        _log.info(
            "lease closed",
            lease_id=lease_id,
            chunk_id=chunk_id,
            reason=reason,
        )
        return seqs


_lease_record_store_conforms: type[IWriteLeaseRecordRepository] = LeaseRecordStore
