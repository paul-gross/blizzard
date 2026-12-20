"""Race the runner store's locking and unique-key writes on a disposable Postgres database.

Each case runs on its own runner store migrated to head, one connection per thread, so no case leans on rows another
left behind. Every unit opens through the production openers and every write goes through a production store method; the
driver only observes backends, holds a unit open, and holds a lock row against one. A two-writer exclusion case holds
the first unit until Postgres names it as what blocks the second; a first-insert case holds every writer at its first
savepoint, after each has missed the row and before any inserts it."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import sqlalchemy as sa
from sqlalchemy import Connection, Engine, event
from structlog import get_logger

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.settings_record.refusals import SettingsRevisionConflict
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.host_records.model import HostRecord, RecordActor, RecordExists
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.outbound_buffer import COMPLETION_KIND
from winter_fleet.runner.leases.asks import AskOnClosedLease, AskService
from winter_fleet.runner.leases.model import Lease, NewLease, NewMint
from winter_fleet.runner.leases.worker_lease import WorkerLease
from winter_fleet.runner.lifecycle.artifacts import PinnedGraphArtifact
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.takeover import (
    SubmissionPending,
    TakeoverHeldReads,
    TakeoverOpenScope,
    TakeoverService,
)
from winter_fleet.runner.operator.attachments import AttachmentService, AttachmentTooLate
from winter_fleet.runner.runtime import runner_store_migrations
from winter_fleet.runner.store import schema as s
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.internal.ask_store import AskStore
from winter_fleet.runner.store.internal.attachment_store import AttachmentStore
from winter_fleet.runner.store.internal.host_graph_artifact_store import GraphArtifactStore
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_record_store import HostWorkspaceStore
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.host_workspace_prompt_store import WorkspacePromptStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.lease_record_store import LeaseRecordStore
from winter_fleet.runner.store.internal.outbound_store import OutboundStore
from winter_fleet.runner.store.internal.pause_store import PauseStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.store.internal.token_store import TokenStore
from winter_fleet.runner.store.internal.transactions import RunnerBoundTransactions, RunnerTransactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import (
    LockedRunnerTransaction,
    RunnerLockKey,
    host_records_lock,
    host_settings_lock,
    hosting_lock,
    runner_lock,
)

_TIMEOUT = 10.0
_NOW = datetime(2026, 7, 12, tzinfo=UTC)
_CLOCK = FixedClock(_NOW)
_A = "rn_proof_a"
_B = "rn_proof_b"
_WRITERS = 8
_SETTING = "proof.key"


def _pid(conn: Connection) -> int:
    return int(conn.execute(sa.text("SELECT pg_backend_pid()")).scalar_one())


class _ObservedLocks:
    """The production lock store, noting the backend each thread's unit takes its locks on."""

    def __init__(self) -> None:
        self._locks = HostLockStore()
        self.pids: dict[str, int] = {}

    def lock_keys(self, conn: object, keys: Sequence[RunnerLockKey]) -> None:
        assert isinstance(conn, Connection)
        self.pids[threading.current_thread().name] = _pid(conn)
        self._locks.lock_keys(conn, keys)


class _Store:
    """One case's migrated runner store, and the production openers over it."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.locks = _ObservedLocks()
        self.errors = RunnerStoreErrorFactory(get_logger("runner_uow_postgres"))

    def connections(self, runner_id: str | None = None) -> RunnerStoreConnections:
        return RunnerStoreConnections(self.engine, self.errors, runner_id)

    def host_units(self) -> RunnerTransactions:
        return RunnerTransactions(self.connections(), self.locks)

    def units(self, runner_id: str) -> RunnerBoundTransactions:
        return RunnerBoundTransactions(self.connections(runner_id), self.locks)

    def take(
        self, units: RunnerTransactions, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()
    ) -> None:
        """Commit one unit taking the locks, so every lock row it names exists."""
        with units.begin() as unit:
            unit.lock_set(keys=keys, leases=leases)

    def rows(self, table: sa.Table) -> list[Any]:
        with self.engine.connect() as conn:
            return list(conn.execute(sa.select(table)))


class _Gate:
    """A point one thread stops at until the driver releases it."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.released = threading.Event()

    def hold(self) -> None:
        self.reached.set()
        if not self.released.wait(_TIMEOUT):
            raise RuntimeError("a held unit was never released")


class _Threads:
    """Named writers and what each raised. Leaving the block releases the gate and joins them."""

    def __init__(self, gate: _Gate | None = None) -> None:
        self.gate = gate or _Gate()
        self._threads: dict[str, threading.Thread] = {}
        self._failures: dict[str, BaseException] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.gate.released.set()
        for thread in self._threads.values():
            thread.join(_TIMEOUT)

    def start(self, name: str, body: Callable[[], None]) -> None:
        def run() -> None:
            try:
                body()
            except BaseException as exc:
                self._failures[name] = exc

        self._threads[name] = threading.Thread(target=run, name=name, daemon=True)
        self._threads[name].start()

    def outcome(self, name: str) -> BaseException | None:
        """What ``name`` raised, once it has finished."""
        self._threads[name].join(_TIMEOUT)
        if self._threads[name].is_alive():
            raise RuntimeError(f"{name} did not finish")
        return self._failures.get(name)

    def succeed(self, *names: str) -> None:
        for name in names or tuple(self._threads):
            failure = self.outcome(name)
            if failure is not None:
                raise RuntimeError(f"{name} failed") from failure

    def wait_held(self, name: str) -> None:
        deadline = time.monotonic() + _TIMEOUT
        while not self.gate.reached.wait(0.02):
            if not self._threads[name].is_alive() or time.monotonic() > deadline:
                self.succeed(name)
                raise RuntimeError(f"{name} never reached its hold point")

    def wait_blocked(self, store: _Store, waiting: str, holder: int) -> None:
        """Return once Postgres names backend ``holder`` as blocking ``waiting``'s."""
        deadline = time.monotonic() + _TIMEOUT
        with store.engine.connect() as conn:
            while time.monotonic() < deadline:
                pid = store.locks.pids.get(waiting)
                if pid is not None:
                    blockers = conn.execute(sa.text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                    if holder in blockers:
                        return
                if not self._threads[waiting].is_alive():
                    self.succeed(waiting)
                    raise RuntimeError(f"{waiting} did not wait for backend {holder}")
                time.sleep(0.02)
        raise RuntimeError(f"{waiting} never blocked on backend {holder}")


def _held_pair(
    store: _Store, gate: _Gate, first: Callable[[], None], second: Callable[[], None]
) -> BaseException | None:
    """Run ``first`` to its hold at ``gate``, then ``second`` until it blocks behind it, then let both finish. Answers
    what ``second`` raised."""
    with _Threads(gate) as threads:
        threads.start("first", first)
        threads.wait_held("first")
        threads.start("second", second)
        threads.wait_blocked(store, "second", store.locks.pids["first"])
        gate.released.set()
        threads.succeed("first")
        return threads.outcome("second")


def _raise_if(failure: BaseException | None) -> None:
    if failure is not None:
        raise RuntimeError("second failed") from failure


def _holding(
    units: RunnerTransactions,
    gate: _Gate,
    write: Callable[[LockedRunnerTransaction], None] = lambda _: None,
    *,
    keys: Sequence[RunnerLockKey] = (),
    leases: Sequence[str] = (),
) -> Callable[[], None]:
    """A unit that takes the locks, writes, then holds at ``gate`` before it commits."""

    def body() -> None:
        with units.begin() as unit:
            write(unit.lock_set(keys=keys, leases=leases))
            gate.hold()

    return body


def _writing(
    units: RunnerTransactions,
    write: Callable[[LockedRunnerTransaction], None] = lambda _: None,
    *,
    keys: Sequence[RunnerLockKey] = (),
    leases: Sequence[str] = (),
) -> Callable[[], None]:
    def body() -> None:
        with units.begin() as unit:
            write(unit.lock_set(keys=keys, leases=leases))

    return body


def _excludes(
    store: _Store,
    units: RunnerTransactions,
    *,
    keys: Sequence[RunnerLockKey] = (),
    leases: Sequence[str] = (),
) -> None:
    gate = _Gate()
    first = _holding(units, gate, keys=keys, leases=leases)
    _raise_if(_held_pair(store, gate, first, _writing(units, keys=keys, leases=leases)))


def _seed_lease(store: _Store, lease_id: str) -> Lease:
    leases = LeaseRecordStore(store.connections(_A))
    chunk_id = f"ch_{lease_id}"
    lease = NewLease(
        lease_id=lease_id,
        chunk_id=chunk_id,
        graph_id="gr_proof",
        node_id="nd_proof",
        node_name="build",
        epoch=1,
        retries_max=2,
        created_at=_NOW,
    )
    from tests.support.runner_mint import new_mint

    leases.record_mint(new_mint(lease))
    seeded = leases.active_lease_for_chunk(chunk_id)
    assert seeded is not None
    return seeded


def _seed_identity(store: _Store, runner_id: str) -> None:
    RunnerIdentityStore(store.connections(runner_id)).record_runner_identity(RunnerIdentity(runner_id, "proof", _NOW))


def _case_lease_lock(store: _Store) -> None:
    lease = _seed_lease(store, "lease_proof")
    store.take(store.units(_A), leases=[lease.lease_id])
    _excludes(store, store.units(_A), leases=[lease.lease_id])


def _case_hosting_lock(store: _Store) -> None:
    store.take(store.host_units(), keys=[hosting_lock()])
    _excludes(store, store.host_units(), keys=[hosting_lock()])


def _runner_settings(store: _Store) -> RunnerSettingsStore:
    return RunnerSettingsStore(store.connections(_A), _CLOCK)


def _write_setting(
    settings: RunnerSettingsStore | HostSettingsStore, value: str, *, if_match: int, unit: LockedRunnerTransaction
) -> None:
    change = Change("edit", {_SETTING: value})
    settings.write(change, if_match=if_match, validate=lambda _: {}, door="api", actor=value, transaction=unit)


def _seed_runner_setting(store: _Store) -> RunnerSettingsStore:
    """The runner's identity and its settings record at revision 1."""
    _seed_identity(store, _A)
    settings = _runner_settings(store)
    with store.units(_A).begin() as unit:
        _write_setting(settings, "seeded", if_match=0, unit=unit.lock_set(keys=[runner_lock(_A)]))
    return settings


def _case_runner_settings_compare_and_set(store: _Store) -> None:
    settings = _seed_runner_setting(store)
    units, keys, gate = store.units(_A), [runner_lock(_A)], _Gate()
    first = _holding(units, gate, lambda unit: _write_setting(settings, "winner", if_match=1, unit=unit), keys=keys)
    second = _writing(units, lambda unit: _write_setting(settings, "loser", if_match=1, unit=unit), keys=keys)
    failure = _held_pair(store, gate, first, second)
    if not isinstance(failure, SettingsRevisionConflict):
        raise RuntimeError("the second writer at one revision was not refused as a conflict") from failure
    snapshot = settings.snapshot()
    values = {key: entry.value for key, entry in snapshot.entries.items()}
    if snapshot.revision != 2 or values != {_SETTING: "winner"}:
        raise RuntimeError(f"expected the winner alone at revision 2, got {snapshot}")
    history = [(change.revision, change.actor) for change in settings.changes(limit=10)]
    if history != [(2, "winner"), (1, "seeded")]:
        raise RuntimeError(f"expected one history row for the winner, got {history}")


class _Abort(Exception):
    pass


def _case_runner_settings_rollback(store: _Store) -> None:
    settings = _seed_runner_setting(store)
    before = (settings.snapshot(), settings.changes(limit=10))
    try:
        with store.units(_A).begin() as unit:
            _write_setting(settings, "discarded", if_match=1, unit=unit.lock_set(keys=[runner_lock(_A)]))
            raise _Abort
    except _Abort:
        pass
    after = (settings.snapshot(), settings.changes(limit=10))
    if after != before:
        raise RuntimeError(f"a raise after the history append left {after}, not {before}")


def _case_absent_resource_lock(store: _Store) -> None:
    _excludes(store, store.host_units(), keys=[runner_lock(_A)])
    held = [(row.namespace, row.key) for row in store.rows(s.store_locks)]
    if held != [("runner", _A)]:
        raise RuntimeError(f"expected one lock row for the runner, got {held}")


def _case_first_host_settings_write(store: _Store) -> None:
    settings = HostSettingsStore(store.connections(), _CLOCK)
    units, keys, gate = store.host_units(), [host_settings_lock()], _Gate()
    first = _holding(units, gate, lambda unit: _write_setting(settings, "first", if_match=0, unit=unit), keys=keys)
    second = _writing(units, lambda unit: _write_setting(settings, "second", if_match=1, unit=unit), keys=keys)
    _raise_if(_held_pair(store, gate, first, second))
    rows = [row.revision for row in store.rows(s.host_settings)]
    history = [change.revision for change in settings.changes(limit=10)]
    if rows != [2] or history != [2, 1]:
        raise RuntimeError(f"expected one host settings row written at 1 then 2, got {rows} and history {history}")


def _case_empty_host_record_kind(store: _Store) -> None:
    keys = [host_records_lock(RecordKind.WORKSPACE)]
    store.take(store.host_units(), keys=keys)
    _excludes(store, store.host_units(), keys=keys)


def _case_host_record_create_race(store: _Store) -> None:
    records = HostWorkspaceStore(store.connections(), _CLOCK)
    units, keys, gate = store.host_units(), [host_records_lock(RecordKind.WORKSPACE)], _Gate()
    store.take(units, keys=keys)
    write = HostRecord.created(RecordKind.WORKSPACE, "ws_proof", {})
    by = RecordActor("proof", "api", _NOW)

    def create(unit: LockedRunnerTransaction) -> None:
        records.apply(write, by, transaction=unit)

    failure = _held_pair(store, gate, _holding(units, gate, create, keys=keys), _writing(units, create, keys=keys))
    if not isinstance(failure, RecordExists):
        raise RuntimeError("the second create of one key was not refused as existing") from failure
    held = [record.key for record in records.records()]
    if held != ["ws_proof"]:
        raise RuntimeError(f"expected one record, got {held}")


def _case_different_keys(store: _Store) -> None:
    units, gate = store.host_units(), _Gate()
    store.take(units, keys=[runner_lock(_A), runner_lock(_B)])
    with _Threads(gate) as threads:
        threads.start("first", _holding(units, gate, keys=[runner_lock(_A)]))
        threads.wait_held("first")
        threads.start("second", _writing(units, keys=[runner_lock(_B)]))
        # Finishing while the first still holds is what shows it did not wait.
        threads.succeed("second")
        gate.released.set()
        threads.succeed("first")


def _case_overlapping_sets(store: _Store) -> None:
    units, held = store.host_units(), runner_lock(_A)
    declared = [host_settings_lock(), held, runner_lock(_B)]
    reverse = [runner_lock(_B), host_settings_lock()]
    store.take(units, keys=declared)
    # Holding one runner's lock row stalls the first between its locks, holding the host settings key alone of the two
    # the sets share. A second taking its own set out of order would then hold a row the first still needs.
    with _Threads() as threads, store.engine.connect() as blocker:
        row = (s.store_locks.c.namespace == held.namespace.value) & (s.store_locks.c.key == held.key)
        blocker.execute(s.store_locks.update().where(row).values(key=held.key))
        threads.start("first", _writing(units, keys=declared))
        threads.wait_blocked(store, "first", _pid(blocker))
        threads.start("second", _writing(units, keys=reverse))
        threads.wait_blocked(store, "second", store.locks.pids["first"])
        blocker.rollback()
        threads.succeed()


class _PassingCheck:
    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        return None


class _HoldingAttachments(AttachmentStore):
    """The production attachment store, holding its unit open once the row is written."""

    def __init__(self, store: RunnerStoreConnections, gate: _Gate) -> None:
        super().__init__(store)
        self._gate = gate

    def record_attachment(self, **attachment: Any) -> None:
        super().record_attachment(**attachment)
        self._gate.hold()


def _attaching(store: _Store, attachments: AttachmentStore, lease: Lease) -> Callable[[], None]:
    service = AttachmentService(
        attachments,
        _CLOCK,
        OutboundStore(store.connections(_A)),
        store.units(_A),
        stage_check=_PassingCheck(),
    )
    return lambda: service.attach(WorkerLease(lease, active=True), name="notes", content="declared")


def _capture(store: _Store, lease: Lease, gate: _Gate | None = None) -> tuple[Callable[[], None], dict[str, str]]:
    """The judgement capture's unit — the attachments read and the completion enqueue under the lease's lock — and
    what it read."""
    connections = store.connections(_A)
    attachments, outbound = AttachmentStore(connections), OutboundStore(connections)
    read: dict[str, str] = {}

    def enqueue(unit: LockedRunnerTransaction) -> None:
        read.update(attachments.attachments_for_lease(lease.lease_id, transaction=unit))
        outbound.enqueue_outbound(
            kind=COMPLETION_KIND,
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            payload=json.dumps(read),
            created_at=_NOW,
            transaction=unit,
        )
        if gate is not None:
            gate.hold()

    return _writing(store.units(_A), enqueue, leases=[lease.lease_id]), read


def _case_capture_then_declaration(store: _Store) -> None:
    lease, gate = _seed_lease(store, "lease_proof"), _Gate()
    capture, read = _capture(store, lease, gate)
    attachments = AttachmentStore(store.connections(_A))
    failure = _held_pair(store, gate, capture, _attaching(store, attachments, lease))
    if not isinstance(failure, AttachmentTooLate):
        raise RuntimeError("an attachment behind the capture was not refused as too late") from failure
    landed = attachments.attachments_for_lease(lease.lease_id)
    if read or landed:
        raise RuntimeError(f"expected no attachment either side of the capture, read {read}, landed {landed}")


def _case_declaration_then_capture(store: _Store) -> None:
    lease, gate = _seed_lease(store, "lease_proof"), _Gate()
    attach = _attaching(store, _HoldingAttachments(store.connections(_A), gate), lease)
    capture, read = _capture(store, lease)
    _raise_if(_held_pair(store, gate, attach, capture))
    if read != {"notes": "declared"}:
        raise RuntimeError(f"the capture behind the attachment read {read}")


def _seed_bound_lease(store: _Store) -> Lease:
    """A spawned, bound lease with a session: what an ask and a takeover decide on."""
    from tests.support.runner_fakes import SqlAlchemyRunnerStore

    lease = _seed_lease(store, "lease_proof")
    facade = SqlAlchemyRunnerStore(store.engine, store.errors, _A)
    facade.record_spawn(
        lease.lease_id,
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-proof"),
        spawned_at=_NOW,
    )
    facade.record_binding(
        chunk_id=lease.chunk_id, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1"
    )
    seeded = facade.active_lease(lease.lease_id)
    assert seeded is not None
    return seeded


def _closing(store: _Store, lease: Lease, gate: _Gate | None = None) -> Callable[[], None]:
    """The attempt close's unit: the closure written under the lease's lock."""
    records = LeaseRecordStore(store.connections(_A))

    def close(unit: LockedRunnerTransaction) -> None:
        records.record_closure(
            lease_id=lease.lease_id,
            chunk_id=lease.chunk_id,
            node_id=lease.node_id,
            reason="released",
            closed_at=_NOW,
            transaction=unit,
        )
        if gate is not None:
            gate.hold()

    return _writing(store.units(_A), close, leases=[lease.lease_id])


class _HoldingAsks(AskStore):
    """The production ask store, holding its unit open once the row is written."""

    def __init__(self, store: RunnerStoreConnections, gate: _Gate) -> None:
        super().__init__(store)
        self._gate = gate

    def record_ask(self, **ask: Any) -> None:
        super().record_ask(**ask)
        self._gate.hold()


def _asking(store: _Store, asks: AskStore, lease: Lease) -> Callable[[], None]:
    from tests.support.runner_fakes import SqlAlchemyRunnerStore

    holds = SqlAlchemyRunnerStore(store.engine, store.errors, _A)
    service = AskService(asks, holds, store.units(_A), _A, _CLOCK)

    def ask() -> None:
        service.record_ask(WorkerLease(lease, active=True), question="which way?", options=[])

    return ask


def _case_closure_then_ask(store: _Store) -> None:
    lease, gate = _seed_bound_lease(store), _Gate()
    ask = _asking(store, AskStore(store.connections(_A)), lease)
    failure = _held_pair(store, gate, _closing(store, lease, gate), ask)
    if not isinstance(failure, AskOnClosedLease):
        raise RuntimeError("an ask behind the closure was not refused") from failure
    if store.rows(s.asks):
        raise RuntimeError(f"expected no ask, got {store.rows(s.asks)}")


def _case_ask_then_closure(store: _Store) -> None:
    lease, gate = _seed_bound_lease(store), _Gate()
    ask = _asking(store, _HoldingAsks(store.connections(_A), gate), lease)
    _raise_if(_held_pair(store, gate, ask, _closing(store, lease)))
    asked = [row.lease_id for row in store.rows(s.asks)]
    closed = [row.lease_id for row in store.rows(s.lease_closures)]
    if asked != [lease.lease_id] or closed != [lease.lease_id]:
        raise RuntimeError(f"expected the ask and then the closure, got asks {asked} and closures {closed}")


class _HoldingEpochs(LeaseRecordStore):
    """The production lease store, holding the takeover's unit open at its last read, before it has written a row the
    capture could queue behind instead of the lease."""

    def __init__(self, store: RunnerStoreConnections, gate: _Gate) -> None:
        super().__init__(store)
        self._gate = gate

    def latest_epoch(self, *args: Any, **kwargs: Any) -> int:
        epoch = super().latest_epoch(*args, **kwargs)
        self._gate.hold()
        return epoch


def _forcing_takeover(store: _Store, lease: Lease, records: LeaseRecordStore) -> Callable[[], None]:
    """A forced takeover open over ``lease``, its scope resolved now, before either writer runs."""
    from tests.support.runner_fakes import (
        FakeHarness,
        FakeProbe,
        FakeProvider,
        SqlAlchemyRunnerStore,
        single_workspace,
    )

    facade = SqlAlchemyRunnerStore(store.engine, store.errors, _A)
    scope = TakeoverOpenScope(
        chunk_id=lease.chunk_id,
        open_takeover=None,
        bindings=facade.bindings_for_chunk(lease.chunk_id),
        active_lease=lease,
        latest_lease_with_session=facade.latest_lease_with_session_for_chunk(lease.chunk_id),
        latest_epoch=facade.latest_epoch(lease.chunk_id),
        workspace_id="ws1",
        binding_ids=facade.held_binding_ids(lease.chunk_id),
    )
    harness = FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None)
    service = TakeoverService(
        _CLOCK,
        FakeProbe(),
        takeover=facade,
        held=TakeoverHeldReads(leases=records, asks=facade, outbound=facade, tokens=facade),
        transactions=store.units(_A),
        runner_id=_A,
        elicitations=facade,
        local_api_url="http://127.0.0.1:8431",
        workspaces=single_workspace(FakeProvider({})),
        harnesses_for_lease=lambda _: HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness)}),
    )

    def take_over() -> None:
        service.open(scope, force=True)

    return take_over


def _case_capture_then_takeover(store: _Store) -> None:
    lease, gate = _seed_bound_lease(store), _Gate()
    takeover = _forcing_takeover(store, lease, LeaseRecordStore(store.connections(_A)))
    capture, _ = _capture(store, lease, gate)
    failure = _held_pair(store, gate, capture, takeover)
    if not isinstance(failure, SubmissionPending):
        raise RuntimeError("a forced takeover behind the capture was not refused") from failure
    if store.rows(s.takeovers) or store.rows(s.lease_tokens):
        raise RuntimeError("the refused takeover wrote a row")


def _case_takeover_then_capture(store: _Store) -> None:
    lease, gate = _seed_bound_lease(store), _Gate()
    takeover = _forcing_takeover(store, lease, _HoldingEpochs(store.connections(_A), gate))
    capture, _ = _capture(store, lease)
    _raise_if(_held_pair(store, gate, takeover, capture))
    taken = [row.lease_id for row in store.rows(s.takeovers)]
    buffered = [row.kind for row in sorted(store.rows(s.outbound_buffer), key=lambda row: row.seq)]
    if taken != [lease.lease_id] or buffered != [LEASE_MINTED, LEASE_MINTED, COMPLETION_KIND]:
        raise RuntimeError(f"expected the fence ahead of the completion, got {taken} and {buffered}")


def _case_lease_writer_then_shell_disposition(store: _Store) -> None:
    from tests.support.runner_fakes import (
        FakeHarness,
        FakeHub,
        FakeProbe,
        FakeProvider,
        SqlAlchemyRunnerStore,
        make_context,
    )

    new = NewLease("lease_shell", "ch_shell", "gr_proof", "nd_proof", "check", 1, 0, _NOW)
    mint = NewMint(new, None, LEASE_MINTED, "{}", shell=True, shell_route_id="route_proof")
    LeaseRecordStore(store.connections(_A)).record_mint(mint)
    facade = SqlAlchemyRunnerStore(store.engine, store.errors, _A)
    ctx = make_context(
        facade,
        hub=FakeHub(default_runner_id=_A),
        provider=FakeProvider({}),
        harness=FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None),
        probe=FakeProbe(),
    )
    ctx = replace(ctx, stores=replace(ctx.stores, transactions=store.units(_A)))
    units, gate = store.units(_A), _Gate()
    holder = _holding(units, gate, leases=[new.lease_id])
    _raise_if(_held_pair(store, gate, holder, OutboundDrain(ctx).run))
    kinds = sorted(row.kind for row in store.rows(s.shell_attempt_events))
    if kinds != ["admitted", "waiting"]:
        raise RuntimeError(f"expected the disposition behind the lease writer, got {kinds}")


@contextmanager
def _meeting_at_first_savepoint(engine: Engine, writers: int) -> Generator[list[str]]:
    """Hold each writer at its first savepoint until all are there; yields the writers that rolled one back."""
    barrier = threading.Barrier(writers, timeout=_TIMEOUT)
    met: set[str] = set()
    rolled_back: list[str] = []

    def before(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        name = threading.current_thread().name
        if statement.startswith("SAVEPOINT") and name not in met:
            met.add(name)
            barrier.wait()
        elif statement.startswith("ROLLBACK TO SAVEPOINT"):
            rolled_back.append(name)

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield rolled_back
    finally:
        event.remove(engine, "before_cursor_execute", before)


def _race_first_inserts(store: _Store, writes: dict[str, Callable[[], None]]) -> list[str]:
    """Run the writers so each misses the row before any inserts it; answers those that lost the insert."""
    with _meeting_at_first_savepoint(store.engine, len(writes)) as lost, _Threads() as threads:
        for name, write in writes.items():
            threads.start(name, write)
        threads.succeed()
    if len(lost) != len(writes) - 1:
        raise RuntimeError(f"expected every writer but one to lose the first insert, got {lost}")
    return lost


def _case_graph_artifact_first_write(store: _Store) -> None:
    artifacts = GraphArtifactStore(store.connections())
    row = PinnedGraphArtifact(name="plan", ordinal=0, kind=ArtifactKind.ASSET, content="pinned")

    def write() -> None:
        artifacts.record_graph_artifacts(graph_id="gr_proof", artifacts=[row], recorded_at=_NOW)

    _race_first_inserts(store, {"first": write, "second": write})
    held = artifacts.graph_artifacts_for_graph("gr_proof")
    if held != [row]:
        raise RuntimeError(f"expected one pinned row, got {held}")


def _case_lease_token_re_mint(store: _Store) -> None:
    tokens = TokenStore(store.connections(_A))
    (loser,) = _race_first_inserts(
        store,
        {name: lambda name=name: tokens.record_lease_token("lease_proof", name, _NOW) for name in ("first", "second")},
    )
    held = [row.token_hash for row in store.rows(s.lease_tokens)]
    if held != [loser]:
        raise RuntimeError(f"expected one token, the last writer's {loser!r}, got {held}")


def _case_workspace_prompt_first_set(store: _Store) -> None:
    prompts = WorkspacePromptStore(store.connections())
    (loser,) = _race_first_inserts(
        store,
        {
            name: lambda name=name: prompts.set_workspace_prompt("ws_proof", prompt=name, at=_NOW)
            for name in ("first", "second")
        },
    )
    held = [row.prompt for row in store.rows(s.workspace_prompt)]
    if held != [loser]:
        raise RuntimeError(f"expected one prompt, the last writer's {loser!r}, got {held}")


def _case_counter_allocation(store: _Store) -> None:
    outbound = OutboundStore(store.connections(_A))
    seqs: list[int] = []

    def enqueue() -> None:
        seqs.append(
            outbound.enqueue_outbound(kind="proof.fact", chunk_id=None, lease_id=None, payload="{}", created_at=_NOW)
        )

    _race_first_inserts(store, {f"writer_{n}": enqueue for n in range(_WRITERS)})
    gapless = list(range(1, _WRITERS + 1))
    rows = sorted(row.seq for row in store.rows(s.outbound_buffer))
    counters = [(row.lane, row.last_seq) for row in store.rows(s.outbox_counters)]
    if sorted(seqs) != gapless or rows != gapless or counters != [(s.OUTBOX_LANE_OUTBOUND, _WRITERS)]:
        raise RuntimeError(f"expected seqs 1..{_WRITERS}, got {sorted(seqs)}, rows {rows}, counter {counters}")


def _case_fact_counter_first_allocation(store: _Store) -> None:
    pauses = PauseStore(store.connections(_A))

    def park() -> None:
        name = threading.current_thread().name
        pauses.record_pause_park(lease_id=f"lease_{name}", chunk_id="ch_proof", parked_at=_NOW)

    _race_first_inserts(store, {f"writer_{n}": park for n in range(_WRITERS)})
    seqs = sorted(row.seq for row in store.rows(s.pause_parks))
    counters = [row.last_seq for row in store.rows(s.fact_counters)]
    if seqs != list(range(1, _WRITERS + 1)) or counters != [_WRITERS]:
        raise RuntimeError(f"expected one counter at {_WRITERS} and gapless seqs, got {counters} and {seqs}")


_CASES: dict[str, Callable[[_Store], None]] = {
    "lease lock excludes": _case_lease_lock,
    "hosting lock excludes": _case_hosting_lock,
    "runner settings compare-and-set": _case_runner_settings_compare_and_set,
    "runner settings rollback": _case_runner_settings_rollback,
    "absent-resource lock excludes": _case_absent_resource_lock,
    "first host settings write": _case_first_host_settings_write,
    "empty host record kind": _case_empty_host_record_kind,
    "host record create race": _case_host_record_create_race,
    "different keys run together": _case_different_keys,
    "overlapping sets, declared order": _case_overlapping_sets,
    "declaration vs. capture, capture first": _case_capture_then_declaration,
    "declaration vs. capture, declaration first": _case_declaration_then_capture,
    "ask vs. closure, closure first": _case_closure_then_ask,
    "ask vs. closure, ask first": _case_ask_then_closure,
    "takeover vs. capture, capture first": _case_capture_then_takeover,
    "takeover vs. capture, takeover first": _case_takeover_then_capture,
    "shell disposition behind a lease writer": _case_lease_writer_then_shell_disposition,
    "graph artifact first write": _case_graph_artifact_first_write,
    "lease token re-mint": _case_lease_token_re_mint,
    "workspace prompt first set": _case_workspace_prompt_first_set,
    "counter allocation": _case_counter_allocation,
    "fact counter, first allocation": _case_fact_counter_first_allocation,
}


@contextmanager
def _migrated_store(url: str) -> Generator[_Store]:
    from tests.support.migrations.store_backends import postgres_database

    with postgres_database(url, prefix="runner_uow") as database:
        runner_store_migrations(database).upgrade("head")
        engine = sa.create_engine(database, connect_args={"options": "-c lock_timeout=7000 -c statement_timeout=9000"})
        try:
            yield _Store(engine)
        finally:
            engine.dispose()


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    url = os.environ.get("BLIZZARD_UOW_POSTGRES_URL")
    if not url:
        raise RuntimeError("BLIZZARD_UOW_POSTGRES_URL must name a disposable-capable Postgres server")

    signal.alarm(300)
    failed: list[str] = []
    for name, case in _CASES.items():
        try:
            with _migrated_store(url) as store:
                case(store)
        except Exception as exc:
            print(f"FAIL {name}: {exc!r} (cause: {exc.__cause__!r})")
            failed.append(name)
        else:
            print(f"PASS {name}")
    if failed:
        raise SystemExit(f"FAILED: {', '.join(failed)}")


if __name__ == "__main__":
    main()
