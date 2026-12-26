"""Exercise hub transaction lock ordering on a disposable Postgres database."""

from __future__ import annotations

import os
import re
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy import Connection, Engine, event
from structlog import get_logger

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.cadence.errands import ErrandKey
from winter_fleet.hub.domain.cadence.mint import mint_lock_keys
from winter_fleet.hub.domain.chunk.model import WorkRef, work_item_lock
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK
from winter_fleet.hub.domain.chunk.ports.queue import BACKLOG_RANKING_LOCK, READY_RANKING_LOCK
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, Door
from winter_fleet.hub.domain.config.check_definitions import (
    CheckAuthoring,
    CheckEdit,
    CheckOwner,
    Definition,
    StaleChecks,
    checks_owner_lock,
)
from winter_fleet.hub.domain.config.credential_naming import CredentialId, credential_lock
from winter_fleet.hub.domain.config.forges import ForgeId, forge_lock
from winter_fleet.hub.domain.config.secrets import secret_lock
from winter_fleet.hub.domain.garden.findings.model import finding_lock
from winter_fleet.hub.domain.garden.proposals.model import garden_proposal_lock
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.observability.egress.repository import EgressCheckpoint, UsagePosition
from winter_fleet.hub.domain.tenancy.teardown import CloseOutcome, LastTenant, TenantTeardown
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.ports import tenant_settings_lock, urgency_lock, urgency_order_lock
from winter_fleet.hub.domain.urgency.services import default_lock_keys
from winter_fleet.hub.runtime import Migrations
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store import transactions as tx
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreErrorFactory
from winter_fleet.hub.store.internal import egress_store
from winter_fleet.hub.store.internal.check_definitions import CheckDefinitionStore
from winter_fleet.hub.store.internal.tenant_teardown_store import DRAIN_ORDER, TenantTeardownStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantClosed, TenantId, UnknownTenant

if TYPE_CHECKING:
    from winter_fleet.hub.domain.chunk.model import Chunk
    from winter_fleet.hub.domain.projects.model import ProjectId
    from winter_fleet.hub.domain.runners.host import Host

_TENANT = "uow_proof"
_TIMEOUT = 10.0
_CLOCK = FixedClock(datetime(2026, 7, 12, tzinfo=UTC))
_PROBE_NAMESPACE = LockNamespace.FLOW


class _CompatibleGuard(ScopedConnections):
    """Test-only open check that does not serialize writers on the tenant row.

    This intentionally does not provide teardown exclusion and must never be used in production.
    """

    def _lock_open_tenant(self, conn: Connection) -> None:
        present = conn.execute(
            sa.select(s.tenants.c.tenant_id).where(s.tenants.c.tenant_id == self.scope.tenant)
        ).first()
        if present is None:
            raise UnknownTenant(self.scope.tenant)
        if conn.execute(
            sa.select(s.tenant_deletions.c.tenant_id).where(s.tenant_deletions.c.tenant_id == self.scope.tenant)
        ).first():
            raise TenantClosed(self.scope.tenant)


_LockSet = tuple[list[str], list[LockKey]]

_RETIRING = UrgencyId("urg_proof")
#: The cadence mint's lock set against the queue's own promote — a fresh chunk naming no row yet, the errand, both
#: ranking locks, the default ``urg_proof``'s, and the fresh pointer's, beside the promoted chunk and both ranking
#: locks — run each way round. Each first writer holds every lock it declares, so the second blocks on the ranking
#: locks and lands only once the first commits.
_MINT: _LockSet = (
    ["n"],
    mint_lock_keys(
        ErrandKey("chr_proof", "scp_proof"),
        promote=True,
        urgencies=default_lock_keys(_RETIRING),
        pointer=WorkRef(source="hub", ref="proof"),
    ),
)
_PROMOTE: _LockSet = (["a"], [READY_RANKING_LOCK, BACKLOG_RANKING_LOCK])
#: A retire of ``urg_proof`` against each default-taking mint and a settings edit, both orders, on the settings' lock.
_RETIRE: _LockSet = (
    ["a"],
    [tenant_settings_lock(), urgency_order_lock(), urgency_lock(_RETIRING), urgency_lock(UrgencyId("urg_other"))],
)
#: A chunk edit setting ``a`` to ``urg_proof`` against the retire, both orders; both lock the row before the key.
_CHUNK_EDIT: _LockSet = (["a"], [urgency_lock(_RETIRING)])
_DEFAULT_MINT: _LockSet = (["n"], default_lock_keys(_RETIRING))
_SETTINGS_EDIT: _LockSet = ([], [tenant_settings_lock(), urgency_lock(_RETIRING)])
#: A config apply creating urgencies, setting the order, and making ``urg_proof`` the default — the settings', the
#: set's, and the named urgency's locks — against the retire, each way round: the settings' lock serializes them, so
#: a retire never commits between the apply's re-checks and its writes.
_APPLY: _LockSet = ([], [tenant_settings_lock(), urgency_order_lock(), urgency_lock(_RETIRING)])
#: A reorder or a create — the set's lock alone — against the retire and against an enable of ``urg_proof``, each way
#: round: both take the set's lock, so the urgencies a reorder decides are live hold still until it commits.
_REORDER: _LockSet = ([], [urgency_order_lock()])
_ENABLE: _LockSet = ([], [urgency_order_lock(), urgency_lock(_RETIRING)])
#: A stop or an operator complete of ``a`` — the chunk row alone — against the retire, each way round: every write
#: that finishes a chunk takes its row lock, so no chunk the retire moves finishes between its re-read and its move.
_FINISH: _LockSet = (["a"], [])
#: Each way round, a retire against an enable naming what it retires: a forge retire (the forge's key) against a
#: repository enable (the forge's and the credential's keys), a credential retire (its key) against a work-source
#: enable, and a secret retire (its key) against an enable of a credential reading it (the credential's, its forge's and
#: its secret's keys). The shared key serializes them, so a retire never commits between an enable judging what it
#: names live and its write.
_FORGE = forge_lock(ForgeId("frg_proof"))
_CREDENTIAL = credential_lock(CredentialId("cred_proof"))
_SECRET = secret_lock("tok_proof")
_FORGE_RETIRE: _LockSet = ([], [_FORGE])
_CREDENTIAL_RETIRE: _LockSet = ([], [_CREDENTIAL])
_SECRET_RETIRE: _LockSet = ([], [_SECRET])
_REFERRER_ENABLE: _LockSet = ([], [_FORGE, _CREDENTIAL])
_CREDENTIAL_ENABLE: _LockSet = ([], [_CREDENTIAL, _FORGE, _SECRET])
#: A proposal edit against a proposal closure, both on the proposal's key, each way round: the closure the edit
#: re-reads under the key is the one that stands when it writes.
_PROPOSAL = garden_proposal_lock("gpr_proof")
_PROPOSAL_EDIT: _LockSet = ([], [_PROPOSAL])
_PROPOSAL_CLOSE: _LockSet = ([], [_PROPOSAL])
#: A chunk delete — the chunk's row, then the work item's key — against a work-item withdraw on that key alone, each
#: way round: the withdraw never commits between the delete's closure re-read and its write.
_ITEM = work_item_lock(WorkRef("hub", "wi_proof"))
_DELETE_CHUNK: _LockSet = (["a"], [_ITEM, DEPENDENCIES_LOCK])
_WITHDRAW_ITEM: _LockSet = ([], [_ITEM])
#: A garden delivery — the plan's chunk row, then the finding's key — against a finding verb on that key alone, each
#: way round.
_FINDING = finding_lock("fnd_proof")
_DELIVER: _LockSet = (["a"], [_FINDING])
_FINDING_VERB: _LockSet = ([], [_FINDING])
_DEP_DECLARE: _LockSet = (["a", "b"], [DEPENDENCIES_LOCK])
_DEP_GROUP: _LockSet = (["c", "d"], [DEPENDENCIES_LOCK])
_DEP_RELEASE: _LockSet = ([], [DEPENDENCIES_LOCK])
_DEP_DELETE: _LockSet = (["a"], [DEPENDENCIES_LOCK])
_LOCK_SETS: dict[str, tuple[_LockSet, _LockSet]] = {
    "disjoint dependency declares": (_DEP_DECLARE, (["c", "d"], [DEPENDENCIES_LOCK])),
    "dependency group, then release": (_DEP_GROUP, _DEP_RELEASE),
    "dependency release, then group": (_DEP_RELEASE, _DEP_GROUP),
    "dependency delete, then disjoint group": (_DEP_DELETE, _DEP_GROUP),
    "dependency group, then disjoint delete": (_DEP_GROUP, _DEP_DELETE),
    "dependency declare, then disjoint group": (_DEP_DECLARE, _DEP_GROUP),
    "dependency group, then disjoint declare": (_DEP_GROUP, _DEP_DECLARE),
    "dependency release, then delete": (_DEP_RELEASE, _DEP_DELETE),
    "dependency delete, then release": (_DEP_DELETE, _DEP_RELEASE),
    "cadence mint, then promote": (_MINT, _PROMOTE),
    "promote, then cadence mint": (_PROMOTE, _MINT),
    "urgency retire, then mint": (_RETIRE, _DEFAULT_MINT),
    "mint, then urgency retire": (_DEFAULT_MINT, _RETIRE),
    "urgency retire, then cadence mint": (_RETIRE, _MINT),
    "cadence mint, then urgency retire": (_MINT, _RETIRE),
    "urgency retire, then settings edit": (_RETIRE, _SETTINGS_EDIT),
    "settings edit, then urgency retire": (_SETTINGS_EDIT, _RETIRE),
    "urgency retire, then chunk edit": (_RETIRE, _CHUNK_EDIT),
    "chunk edit, then urgency retire": (_CHUNK_EDIT, _RETIRE),
    "config apply, then urgency retire": (_APPLY, _RETIRE),
    "urgency retire, then config apply": (_RETIRE, _APPLY),
    "urgency retire, then reorder": (_RETIRE, _REORDER),
    "reorder, then urgency retire": (_REORDER, _RETIRE),
    "urgency retire, then stop": (_RETIRE, _FINISH),
    "stop, then urgency retire": (_FINISH, _RETIRE),
    "urgency retire, then complete": (_RETIRE, _FINISH),
    "complete, then urgency retire": (_FINISH, _RETIRE),
    "urgency enable, then reorder": (_ENABLE, _REORDER),
    "reorder, then urgency enable": (_REORDER, _ENABLE),
    "forge retire, then repository enable": (_FORGE_RETIRE, _REFERRER_ENABLE),
    "repository enable, then forge retire": (_REFERRER_ENABLE, _FORGE_RETIRE),
    "secret retire, then credential enable": (_SECRET_RETIRE, _CREDENTIAL_ENABLE),
    "credential enable, then secret retire": (_CREDENTIAL_ENABLE, _SECRET_RETIRE),
    "credential retire, then work-source enable": (_CREDENTIAL_RETIRE, _REFERRER_ENABLE),
    "work-source enable, then credential retire": (_REFERRER_ENABLE, _CREDENTIAL_RETIRE),
    "proposal edit, then proposal closure": (_PROPOSAL_EDIT, _PROPOSAL_CLOSE),
    "proposal closure, then proposal edit": (_PROPOSAL_CLOSE, _PROPOSAL_EDIT),
    "chunk delete, then work-item withdraw": (_DELETE_CHUNK, _WITHDRAW_ITEM),
    "work-item withdraw, then chunk delete": (_WITHDRAW_ITEM, _DELETE_CHUNK),
    "garden delivery, then finding verb": (_DELIVER, _FINDING_VERB),
    "finding verb, then garden delivery": (_FINDING_VERB, _DELIVER),
}


def _canonical(chunks: Sequence[str], keys: Sequence[LockKey]) -> list[str]:
    """The order the store takes a lock set in: chunk ids, then keys by namespace and key."""
    return [*sorted(chunks), *(f"{lock.namespace}/{lock.key}" for lock in sorted(keys))]


def _pid(conn: Connection) -> int:
    return int(conn.execute(sa.text("SELECT pg_backend_pid()")).scalar_one())


def _wait_for_block(engine: Engine, waiting: int, holder: int) -> None:
    deadline = time.monotonic() + _TIMEOUT
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            blockers = conn.execute(sa.text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting}).scalar_one()
            if holder in blockers:
                return
            time.sleep(0.02)
    raise RuntimeError(f"backend {waiting} did not block on backend {holder}")


def _run_pair(engine: Engine, *, kind: str, production_guard: bool) -> None:
    errors = HubStoreErrorFactory(get_logger("uow_postgres"))
    scope = StoreScope(TenantId(_TENANT))
    store = (
        HubStoreConnections(engine, errors).scoped(scope)
        if production_guard
        else _CompatibleGuard(engine, errors, scope)
    )
    held = threading.Event()
    second_started = threading.Event()
    release = threading.Event()
    pids: dict[str, int] = {}
    acquired: dict[str, list[str]] = {"first": [], "second": []}
    failures: list[BaseException] = []
    original_chunk, original_keys = tx.lock_chunk_row, tx.lock_keys

    sets = _LOCK_SETS.get(kind)
    # The first writer holds once it has taken every lock it declares, or its first when the two sets mirror.
    hold_after = len(sets[0][0]) + len(sets[0][1]) if sets is not None else 1

    def observe(conn: Connection, name: str, operation: Callable[[], None]) -> None:
        worker = threading.current_thread().name
        pids[worker] = _pid(conn)
        if worker == "second":
            second_started.set()
        operation()
        acquired[worker].append(name)
        if worker == "first" and len(acquired[worker]) == hold_after:
            held.set()
            if not release.wait(_TIMEOUT):
                raise TimeoutError("first writer was not released")

    def chunk_lock(conn: Connection, chunk_id: str) -> None:
        observe(conn, chunk_id, lambda: original_chunk(conn, chunk_id))

    def key_lock(conn: Connection, namespace: LockNamespace, keys: Sequence[str]) -> None:
        observe(conn, f"{namespace}/{keys[0]}", lambda: original_keys(conn, namespace, keys))

    def writer(reverse: bool) -> None:
        try:
            with tx.HubTransactions(store).begin() as unit:
                if sets is not None:
                    chunks, keys = sets[1] if reverse else sets[0]
                    unit.lock_set(chunks=chunks, keys=keys)
                elif kind == "chunks":
                    unit.lock_chunks(["b", "a"] if reverse else ["a", "b"])
                else:
                    keys = [LockKey(LockNamespace.WORK_REF, "b"), LockKey(LockNamespace.CADENCE_ERRAND, "a")]
                    unit.lock_set(keys=keys if reverse else list(reversed(keys)))
        except BaseException as exc:
            failures.append(exc)

    tx.lock_chunk_row, tx.lock_keys = chunk_lock, key_lock
    first = threading.Thread(target=writer, args=(False,), name="first", daemon=True)
    second = threading.Thread(target=writer, args=(True,), name="second", daemon=True)
    try:
        first.start()
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"first writer failed to acquire a lock: {failures}")
        second.start()
        if production_guard:
            # The second writer cannot reach the decision lock until the tenant guard returns.
            deadline = time.monotonic() + _TIMEOUT
            with engine.connect() as conn:
                while time.monotonic() < deadline:
                    rows = (
                        conn.execute(
                            sa.text("SELECT pid FROM pg_stat_activity WHERE :holder = ANY(pg_blocking_pids(pid))"),
                            {"holder": pids["first"]},
                        )
                        .scalars()
                        .all()
                    )
                    if rows:
                        break
                    time.sleep(0.02)
                else:
                    raise RuntimeError("production tenant guard did not block the second writer")
            if second_started.is_set():
                raise RuntimeError("second writer reached a decision lock before the production guard released")
        else:
            if not second_started.wait(_TIMEOUT):
                raise RuntimeError(f"second writer failed to reach decision lock: {failures}")
            if pids["first"] == pids["second"]:
                raise RuntimeError("writers did not use independent Postgres connections")
            _wait_for_block(engine, pids["second"], pids["first"])
        release.set()
        first.join(_TIMEOUT)
        second.join(_TIMEOUT)
        if first.is_alive() or second.is_alive() or failures:
            raise RuntimeError(f"writers did not both complete: {failures}")
        if sets is not None:
            expected_by = {worker: _canonical(*sets[index]) for index, worker in enumerate(("first", "second"))}
        else:
            expected = ["a", "b"] if kind == "chunks" else ["cadence_errand/a", "work_ref/b"]
            expected_by = {"first": expected, "second": expected}
        if acquired != expected_by:
            raise RuntimeError(f"noncanonical lock order: {acquired}")
        print(f"PASS {kind}: {'production guard' if production_guard else 'decision-row contention'}")
    finally:
        release.set()
        first.join(_TIMEOUT)
        if second.ident is not None:
            second.join(_TIMEOUT)
        tx.lock_chunk_row, tx.lock_keys = original_chunk, original_keys


class _Events:
    """A stand-in for the hub event log: the proof reads no events."""

    def record(self, **_: object) -> None:
        return None


def _unit_pid(transaction: object) -> int:
    """The backend pid of the connection a unit's transaction holds."""
    return _pid(cast("Any", transaction).unit.conn)


def _wait_for_blocked_by(engine: Engine, holder: int) -> None:
    """Wait until some backend is blocked by backend ``holder``."""
    deadline = time.monotonic() + _TIMEOUT
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            blocked = conn.execute(
                sa.text("SELECT pid FROM pg_stat_activity WHERE :holder = ANY(pg_blocking_pids(pid))"),
                {"holder": holder},
            ).all()
            if blocked:
                return
            time.sleep(0.02)
    raise RuntimeError(f"no backend blocked on backend {holder}")


class _Hub:
    """The production pieces over one migrated engine, as ``composition`` wires them."""

    def __init__(self, engine: Engine, root: Path) -> None:
        self.engine = engine
        self.root = root
        self.errors = HubStoreErrorFactory(get_logger("uow_postgres"))
        self.connections = HubStoreConnections(engine, self.errors)
        self.store = TenantTeardownStore(self.connections)
        self.teardown = TenantTeardown(
            teardowns=self.store,
            units=self.unit,
            closed=lambda _tenant: None,
            events=_Events(),
            clock=_CLOCK,
        )

    def scoped(self, tenant: str) -> ScopedConnections:
        return self.connections.scoped(StoreScope(TenantId(tenant)))

    def unit(self, tenant: TenantId) -> tx.HubTransactions:
        return tx.HubTransactions(self.scoped(tenant))

    @cached_property
    def world(self) -> _World:
        """The wired hub over this store, built on first use and shared by every case racing its domain verbs."""
        return _World(self)

    def create_tenant(self, tenant: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                sa.insert(s.tenants).values(tenant_id=tenant, name=tenant, created_at=_CLOCK.now(), created_by="proof")
            )

    def probe_rows(self, tenant: str) -> int:
        with self.engine.connect() as conn:
            return int(
                conn.execute(
                    sa.select(sa.func.count())
                    .select_from(s.keyed_locks)
                    .where(s.keyed_locks.c.tenant_id == tenant, s.keyed_locks.c.namespace == _PROBE_NAMESPACE)
                ).scalar_one()
            )


class _Threads:
    """Named worker threads whose outcomes (the exception each ended on, or ``None``) are kept by name."""

    def __init__(self) -> None:
        self.outcomes: dict[str, BaseException | None] = {}
        self.threads: list[threading.Thread] = []

    def start(self, name: str, target: Callable[[], object]) -> None:
        def run() -> None:
            try:
                target()
                self.outcomes[name] = None
            except BaseException as exc:
                self.outcomes[name] = exc

        thread = threading.Thread(target=run, name=name, daemon=True)
        self.threads.append(thread)
        thread.start()

    def join(self) -> None:
        for thread in self.threads:
            thread.join(_TIMEOUT)
            if thread.is_alive():
                raise RuntimeError(f"thread {thread.name} did not finish")


def _writes_a_probe(hub: _Hub, tenant: str, key: str, hold: Callable[[int], None] | None = None) -> None:
    """A scoped write that locks one key (inserting its ``keyed_locks`` row) and then holds, if asked."""
    with hub.unit(TenantId(tenant)).begin() as unit:
        unit.lock_set(keys=[LockKey(_PROBE_NAMESPACE, key)])
        if hold is not None:
            hold(_unit_pid(unit))


def _close_holding(hub: _Hub, tenant: str, held: threading.Event, release: threading.Event, pids: dict[str, int]):
    """Close ``tenant`` through the production teardown, holding after the deletion fact is written, before commit."""
    original = hub.store.close

    def close(transaction: Any, tenant: TenantId, *, by: str, at: datetime) -> None:
        original(transaction, tenant, by=by, at=at)
        pids["closer"] = _unit_pid(transaction)
        held.set()
        if not release.wait(_TIMEOUT):
            raise TimeoutError("close was not released")

    vars(hub.store)["close"] = close
    return lambda: hub.teardown.close(TenantId(tenant), by="proof")


def _case_closed_tenant_write_holds(hub: _Hub) -> None:
    """A write holds its tenant's row while a close of the tenant waits: the write commits, then the close closes."""
    tenant = "closing_after_write"
    hub.create_tenant(tenant)
    held, release = threading.Event(), threading.Event()
    pids: dict[str, int] = {}
    threads = _Threads()

    def hold(pid: int) -> None:
        pids["writer"] = pid
        held.set()
        if not release.wait(_TIMEOUT):
            raise TimeoutError("write was not released")

    threads.start("write", lambda: _writes_a_probe(hub, tenant, "w", hold))
    try:
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"write failed to hold: {threads.outcomes}")
        outcome: list[CloseOutcome] = []
        threads.start("close", lambda: outcome.append(hub.teardown.close(TenantId(tenant), by="proof")))
        _wait_for_blocked_by(hub.engine, pids["writer"])
    finally:
        release.set()
        threads.join()
    failures = {name: exc for name, exc in threads.outcomes.items() if exc is not None}
    if failures:
        raise RuntimeError(f"expected both to complete: {failures}")
    if hub.probe_rows(tenant) != 1 or outcome != [CloseOutcome.CLOSED]:
        raise RuntimeError(f"the write did not commit before the close: rows={hub.probe_rows(tenant)} close={outcome}")


def _case_closed_tenant_close_holds(hub: _Hub) -> None:
    """A close holds the tenant's row while a write waits: the write refuses ``TenantClosed`` and writes nothing."""
    tenant = "closing_before_write"
    hub.create_tenant(tenant)
    held, release = threading.Event(), threading.Event()
    pids: dict[str, int] = {}
    threads = _Threads()
    threads.start("close", _close_holding(hub, tenant, held, release, pids))
    try:
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"close failed to hold: {threads.outcomes}")
        threads.start("write", lambda: _writes_a_probe(hub, tenant, "w"))
        _wait_for_blocked_by(hub.engine, pids["closer"])
    finally:
        release.set()
        threads.join()
        vars(hub.store).pop("close", None)
    if threads.outcomes.get("close") is not None:
        raise RuntimeError(f"the close failed: {threads.outcomes['close']!r}")
    refusal = threads.outcomes.get("write")
    if not isinstance(refusal, TenantClosed):
        raise RuntimeError(f"a write that waited on a committed close was not refused: {refusal!r}")
    if hub.probe_rows(tenant):
        raise RuntimeError("a refused write left a row in the closed tenant")


def _case_two_closes_last_tenants(hub: _Hub) -> None:
    """Two closes of the last two open tenants: one commits, the other refuses ``LastTenant``."""
    first_tenant, second_tenant = "last_one", "last_two"
    hub.create_tenant(first_tenant)
    hub.create_tenant(second_tenant)
    with hub.engine.connect() as conn:
        open_now = (
            conn.execute(
                sa.select(s.tenants.c.tenant_id).where(
                    ~sa.exists().where(s.tenant_deletions.c.tenant_id == s.tenants.c.tenant_id)
                )
            )
            .scalars()
            .all()
        )
    for other in open_now:
        if other not in (first_tenant, second_tenant):
            hub.teardown.close(TenantId(other), by="proof")
    held, release = threading.Event(), threading.Event()
    pids: dict[str, int] = {}
    threads = _Threads()
    threads.start("first", _close_holding(hub, first_tenant, held, release, pids))
    try:
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"first close failed to hold: {threads.outcomes}")
        vars(hub.store).pop("close", None)
        threads.start("second", lambda: hub.teardown.close(TenantId(second_tenant), by="proof"))
        _wait_for_blocked_by(hub.engine, pids["closer"])
    finally:
        release.set()
        threads.join()
        vars(hub.store).pop("close", None)
    if threads.outcomes.get("first") is not None:
        raise RuntimeError(f"the first close failed: {threads.outcomes['first']!r}")
    if not isinstance(threads.outcomes.get("second"), LastTenant):
        raise RuntimeError(f"the second close was not refused LastTenant: {threads.outcomes.get('second')!r}")
    if hub.store.deletion(TenantId(second_tenant)) is not None:
        raise RuntimeError("both of the last two tenants closed")


def _case_drain_under_foreign_keys(hub: _Hub) -> None:
    """A tenant with a row in every table it owns drains and completes with foreign keys enforced."""
    from hub_tenant_seed import seed_tenant

    tenant = "draining"
    hub.create_tenant("draining_spare")
    hub.create_tenant(tenant)
    connections = hub.scoped(tenant)
    with connections.write("seed_tenant") as conn:
        seed_tenant(connections, conn)
    with hub.engine.connect() as conn:
        empty = [
            table.name
            for table in DRAIN_ORDER
            if conn.execute(
                sa.select(sa.literal(1)).select_from(table).where(table.c.tenant_id == tenant).limit(1)
            ).first()
            is None
        ]
    if empty:
        raise RuntimeError(f"the seed left tables of DRAIN_ORDER with no row of the tenant: {empty}")
    hub.teardown.close(TenantId(tenant), by="proof")
    hub.teardown.advance(TenantId(tenant), budget=1_000_000)
    with hub.engine.connect() as conn:
        left = [
            table.name
            for table in DRAIN_ORDER
            if conn.execute(
                sa.select(sa.literal(1)).select_from(table).where(table.c.tenant_id == tenant).limit(1)
            ).first()
            is not None
        ]
        present = conn.execute(sa.select(s.tenants.c.tenant_id).where(s.tenants.c.tenant_id == tenant)).first()
    deletion = hub.store.deletion(TenantId(tenant))
    if left or present is not None or deletion is None or deletion.deleted_at is None:
        raise RuntimeError(f"the drain left rows in {left}, tenant row {present}, deletion {deletion}")


def _case_different_keys_do_not_exclude(hub: _Hub) -> None:
    """Two units of one tenant declaring different keys, with a guard that takes no tenant-row lock: neither waits."""
    tenant = "keys_apart"
    hub.create_tenant(tenant)
    scope = StoreScope(TenantId(tenant))
    store = _CompatibleGuard(hub.engine, hub.errors, scope)
    held, release, second_done = threading.Event(), threading.Event(), threading.Event()
    threads = _Threads()

    def write(key: str, hold: bool) -> None:
        with tx.HubTransactions(store).begin() as unit:
            unit.lock_set(keys=[LockKey(_PROBE_NAMESPACE, key)])
            if hold:
                held.set()
                if not release.wait(_TIMEOUT):
                    raise TimeoutError("first writer was not released")
            else:
                second_done.set()

    threads.start("first", lambda: write("k1", True))
    try:
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"first writer failed to hold: {threads.outcomes}")
        threads.start("second", lambda: write("k2", False))
        if not second_done.wait(_TIMEOUT):
            raise RuntimeError("a unit declaring a different key waited on the first")
    finally:
        release.set()
        threads.join()
    failures = {name: exc for name, exc in threads.outcomes.items() if exc is not None}
    if failures or hub.probe_rows(tenant) != 2:
        raise RuntimeError(f"expected both units to commit their keys: {failures}, rows={hub.probe_rows(tenant)}")


def _case_egress_cursor_serialization(hub: _Hub, *, first_is_pass: bool) -> None:
    """A waiting reset reads its predecessor after the writer holding the cursor lock commits."""
    store = egress_store.EgressStore(hub.connections, hub_events=cast("Any", None), usage=cast("Any", None))
    dataset = "proof_pass" if first_is_pass else "proof_resets"
    now = _CLOCK.now()

    def checkpoint(position: int, recorded: int) -> EgressCheckpoint:
        return EgressCheckpoint(
            dataset, None, UsagePosition(now + timedelta(seconds=position)), 0, (), now + timedelta(seconds=recorded)
        )

    first_record = checkpoint(10, 20)
    reset_record = checkpoint(5, 10)
    held, waiting, release = threading.Event(), threading.Event(), threading.Event()
    pids: dict[str, int] = {}
    outcomes: dict[str, EgressCheckpoint | bool | None] = {}
    threads = _Threads()
    original = egress_store.lock_hub

    def lock(conn: Connection, key: Any) -> None:
        name = threading.current_thread().name
        pids[name] = _pid(conn)
        isolation = conn.execute(sa.text("SHOW transaction_isolation")).scalar_one()
        if isolation != "read committed":
            raise RuntimeError(f"unexpected isolation: {isolation}")
        if name == "second":
            waiting.set()
        original(conn, key)
        if name == "first":
            held.set()
            if not release.wait(_TIMEOUT):
                raise TimeoutError("first cursor writer was not released")

    def first() -> None:
        if first_is_pass:
            outcomes["first"] = store.append_cursor(first_record, after=None)
        else:
            outcomes["first"] = store.reset_cursor(first_record)

    def second() -> None:
        outcomes["second"] = store.reset_cursor(reset_record)

    egress_store.lock_hub = lock
    try:
        threads.start("first", first)
        if not held.wait(_TIMEOUT):
            raise RuntimeError(f"first cursor writer failed to hold: {threads.outcomes}")
        threads.start("second", second)
        if not waiting.wait(_TIMEOUT):
            raise RuntimeError(f"second cursor writer failed to reach lock: {threads.outcomes}")
        if pids["first"] == pids["second"]:
            raise RuntimeError("cursor writers did not use independent connections")
        _wait_for_block(hub.engine, pids["second"], pids["first"])
    finally:
        release.set()
        try:
            threads.join()
        finally:
            egress_store.lock_hub = original
    failures = {name: exc for name, exc in threads.outcomes.items() if exc is not None}
    if failures:
        raise RuntimeError(f"cursor writers failed: {failures}")
    if outcomes.get("first") != (True if first_is_pass else None):
        raise RuntimeError(f"unexpected first result: {outcomes}")
    predecessor = outcomes.get("second")
    if (
        not isinstance(predecessor, EgressCheckpoint)
        or predecessor.position != first_record.position
        or predecessor.recorded_at != first_record.recorded_at
        or predecessor.cursor_id is None
    ):
        raise RuntimeError(f"reset did not return the committed predecessor: {predecessor}")
    current = store.newest_cursor(dataset)
    if current is None or current.position != reset_record.position or current.recorded_at != reset_record.recorded_at:
        raise RuntimeError(f"reset is not current: {current}")
    if store.append_cursor(checkpoint(30, 30), after=predecessor.cursor_id):
        raise RuntimeError("stale pass appended after reset")
    if store.newest_cursor(dataset) != current:
        raise RuntimeError("stale pass changed the current cursor")


def _case_egress_pass_then_reset(hub: _Hub) -> None:
    _case_egress_cursor_serialization(hub, first_is_pass=True)


def _case_egress_queued_resets(hub: _Hub) -> None:
    _case_egress_cursor_serialization(hub, first_is_pass=False)


def _case_check_definitions(hub: _Hub) -> None:
    """Contend on the owner itself without the production tenant guard serializing the race."""
    tenant = TenantId("check_edits")
    hub.create_tenant(tenant)
    store = _CompatibleGuard(hub.engine, hub.errors, StoreScope(tenant))
    owner = CheckOwner(project_id="proj_checks")
    with hub.engine.begin() as conn:
        conn.execute(
            sa.insert(s.projects).values(
                tenant_id=tenant,
                project_id=owner.project_id,
                slug="checks",
                name="Checks",
                description="",
                color="red",
                created_at=_CLOCK.now(),
                revision=1,
            )
        )
    checks = CheckDefinitionStore(store)
    units = tx.HubTransactions(store)
    threads = _Threads()
    first = Definition("test", "first")
    second = Definition("test", "second")
    ctx = ChangeContext("operator", Door.API)
    authoring = CheckAuthoring(checks, units, _CLOCK)
    with units.begin() as unit:
        transaction = unit.lock_set(keys=[checks_owner_lock(owner)])
        current = checks.for_update(owner, transaction)
        edit = CheckEdit(0, definition=first)
        rows = edit.apply(current, owner.scope())
        kind, key = owner.history_key()
        change = ConfigChange.of(
            ctx, kind, key, 1, ChangeOp.EDIT, edit.diff(current), _CLOCK.now(), project_id=owner.project_id
        )
        threads.start("second", lambda: authoring.edit(owner, CheckEdit(0, definition=second), ctx))
        _wait_for_blocked_by(hub.engine, _unit_pid(transaction))
        checks.replace_local(owner, 0, rows, change, transaction)
    threads.join()
    conflict = threads.outcomes["second"]
    if not isinstance(conflict, StaleChecks) or conflict.revision != 1:
        raise RuntimeError(f"expected stale checks at revision one, got {conflict!r}")
    saved = checks.get(owner)
    if saved.revision != 1 or saved.local != (first,):
        raise RuntimeError("competing check writes did not preserve the single winner")


def _case_duplicate_shell_completion(hub: _Hub) -> None:
    """Both callers pass the optimistic replay probe before either takes the chunk lock."""
    from tests.support.scaffolding import build_hub, chunk_rows
    from tests.support.shell_visit import ShellVisit
    from winter_fleet.hub.store.internal.chunk_movement_store import ChunkMovementStore

    with tempfile.TemporaryDirectory() as root:
        harness = build_hub(Path(root), migrated_engine=hub.engine)
        visit = ShellVisit(harness)
        entrants = threading.Barrier(2, timeout=_TIMEOUT)
        probe = ChunkMovementStore.accepted_transition_target

        def race(store: ChunkMovementStore, *args: Any, **kwargs: Any) -> str | None:
            result = probe(store, *args, **kwargs)
            entrants.wait()
            return result

        def submit() -> None:
            answer = visit.complete()
            if answer["outcome"] != "done":
                raise RuntimeError(f"duplicate shell submission refused: {answer}")

        with patch.object(ChunkMovementStore, "accepted_transition_target", race):
            threads = _Threads()
            threads.start("first", submit)
            threads.start("second", submit)
            threads.join()
        if any(threads.outcomes.values()):
            raise RuntimeError(f"shell submissions failed: {threads.outcomes}")
        for table in (s.transitions, s.artifacts):
            if chunk_rows(harness, table, visit.chunk_id) != 1:
                raise RuntimeError(f"expected one row in {table.name} after duplicate shell submissions")


#: The table a data-changing statement writes.
_WRITTEN_TABLE = re.compile(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+(\w+)")


def _written_table(statement: str) -> str | None:
    match = _WRITTEN_TABLE.match(statement)
    return match.group(1) if match else None


def _race(
    hub: _Hub,
    first: Callable[[], object],
    second: Callable[[], object],
    *,
    wrote: sa.Table,
    beneath: sa.Table | None = None,
    opens_on: sa.Table = s.tenants,
) -> tuple[object, object]:
    """Run two production verbs so that they overlap, and answer what each returned, or the exception it raised.

    ``first`` is paused as it commits the transaction that wrote ``wrote``: everything is written, nothing is visible.
    ``second`` then runs from its own unlocked reads until Postgres reports it blocked by ``first``'s backend, at a
    statement writing the table whose lock must hold it back; only then does ``first`` commit. That table is ``tenants``
    under the production guard, since every scoped write opens on its tenant's row. ``beneath`` names the table of a
    narrower lock instead, and swaps in the guard that takes no tenant-row lock, so that lock alone orders the two.
    ``opens_on`` names the table a unit that locks before its tenant's row opens on."""
    held, release = threading.Event(), threading.Event()
    pids: dict[str, int] = {}
    answers: dict[str, object] = {}
    written = threading.Event()
    threads = _Threads()
    waits_on = opens_on if beneath is None else beneath

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if threading.current_thread().name == "first" and _written_table(statement) == wrote.name:
            written.set()

    def pause(conn: Connection) -> None:
        if threading.current_thread().name != "first" or not written.is_set() or held.is_set():
            return
        pids["first"] = conn.connection.driver_connection.info.backend_pid  # pyright: ignore[reportOptionalMemberAccess]
        held.set()
        if not release.wait(_TIMEOUT):
            raise TimeoutError("first verb was not released")

    def keep(name: str, verb: Callable[[], object]) -> Callable[[], None]:
        def run() -> None:
            answers[name] = verb()

        return run

    guard = (
        nullcontext()
        if beneath is None
        else patch.object(ScopedConnections, "_lock_open_tenant", _CompatibleGuard._lock_open_tenant)  # pyright: ignore[reportPrivateUsage]
    )
    event.listen(hub.engine, "before_cursor_execute", note)
    event.listen(hub.engine, "commit", pause)
    try:
        with guard:
            threads.start("first", keep("first", first))
            try:
                _await_hold(threads, held, wrote)
                threads.start("second", keep("second", second))
                _await_blocked_write(hub.engine, threads, pids["first"], waits_on)
            finally:
                release.set()
                threads.join()
    finally:
        event.remove(hub.engine, "commit", pause)
        event.remove(hub.engine, "before_cursor_execute", note)
    outcome = {name: exc if exc is not None else answers[name] for name, exc in threads.outcomes.items()}
    return outcome["first"], outcome["second"]


def _await_hold(threads: _Threads, held: threading.Event, wrote: sa.Table) -> None:
    """Wait for the first verb to pause, or fail at once when it ended without committing a write to ``wrote``."""
    deadline = time.monotonic() + _TIMEOUT
    while not held.wait(0.02):
        if "first" in threads.outcomes or time.monotonic() > deadline:
            raise RuntimeError(f"first verb never committed a write to {wrote.name}: {threads.outcomes}")


def _await_blocked_write(engine: Engine, threads: _Threads, holder: int, waits_on: sa.Table) -> None:
    """Wait until backend ``holder`` blocks another, whose waiting statement must write ``waits_on``."""
    deadline = time.monotonic() + _TIMEOUT
    blocked_by = sa.text("SELECT query FROM pg_stat_activity WHERE :holder = ANY(pg_blocking_pids(pid))")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(blocked_by, {"holder": holder}).scalars().all()
            if waiting:
                if [_written_table(query) for query in waiting] != [waits_on.name]:
                    raise RuntimeError(f"expected one wait on {waits_on.name}, found {waiting}")
                return
            if "second" in threads.outcomes:
                raise RuntimeError(f"second verb finished without waiting on the first: {threads.outcomes['second']!r}")
            time.sleep(0.02)
    raise RuntimeError("second verb neither finished nor waited on the first")


def _expect(holds: bool, claim: str, *seen: object) -> None:
    """Fail the case, naming what it saw, unless its one allowed outcome holds."""
    if not holds:
        raise RuntimeError(f"expected {claim}; saw {seen!r}")


class _World:
    """The wired hub's domain verbs over the migrated store, and the records the races share. Every record a case makes
    is named by :meth:`fresh`, so a case runs again under another guard without meeting its own earlier rows."""

    def __init__(self, hub: _Hub) -> None:
        from tests.support.gate_decisions import GATE_YAML
        from tests.support.scaffolding import build_hub
        from tests.support.shell_visit import mint
        from winter_fleet.hub.domain.graph.model import IReadGraphRepository

        self.hub = hub
        self.harness = build_hub(hub.root, migrated_engine=hub.engine)
        self.tenant = self.harness.tenant
        # The newest graph of the default's name is the one an ingest pins, and another case mints one at this instant.
        self.harness.clock.advance(timedelta(seconds=1))
        graph = self.get(IReadGraphRepository).get(mint(self.harness, GATE_YAML))
        if graph is None:
            raise RuntimeError("the minted graph is not stored")
        self.graph = graph
        self._made = 0

    def get[T](self, adapter: type[T]) -> T:
        return self.harness.default_adapter(adapter)

    def fresh(self, stem: str) -> str:
        self._made += 1
        return f"{stem}-{self._made}"

    def chunk(self) -> Chunk:
        """A fresh ready chunk of the default project, on :attr:`graph`."""
        from tests.support.scaffolding import ingest
        from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository

        self._made += 1
        chunk_id = ingest(self.harness, [{"source": "default", "ref": str(1000 + self._made)}])
        chunk = self.get(IReadChunkRecordRepository).get(chunk_id)
        if chunk is None:
            raise RuntimeError(f"chunk {chunk_id} is not stored")
        _expect(chunk.graph_id == self.graph.graph_id, "the chunk on the world's graph", chunk.graph_id)
        return chunk

    def runner(self) -> str:
        from tests.support.scaffolding import seed_runner

        runner_id = self.fresh("racer")
        seed_runner(self.harness, runner_id)
        return runner_id

    def leased(self) -> tuple[Chunk, str]:
        """A chunk a fresh runner claimed and holds a lease on, at epoch 1, and that runner."""
        from tests.support.scaffolding import claim_route, report_lease

        chunk, runner_id = self.chunk(), self.runner()
        claim_route(self.harness, chunk.chunk_id, runner_id=runner_id)
        ack = report_lease(self.harness, chunk.chunk_id, epoch=1, seq=1, runner_id=runner_id)
        _expect(ack["applied"] == [1], "the lease to land", ack)
        return chunk, runner_id

    def host(self) -> Host:
        from winter_fleet.hub.domain.runners.host import IReadHostRegistry
        from winter_fleet.hub.domain.runners.host_enrollment import HostEnrollmentService

        added = self.get(HostEnrollmentService).add(self.fresh("host"), by="proof")
        host = self.get(IReadHostRegistry).get_host(added.host_id)
        if host is None:
            raise RuntimeError(f"host {added.host_id} is not stored")
        return host

    def project(self) -> ProjectId:
        from tests.support.scaffolding import seed_project

        return seed_project(self.hub.engine, self.fresh("race"))

    def rows(self, table: sa.Table, **match: object) -> Sequence[sa.Row[Any]]:
        """The tenant's rows of ``table`` matching each named column."""
        criteria = [table.c.tenant_id == self.tenant, *(table.c[name] == value for name, value in match.items())]
        with self.hub.engine.connect() as conn:
            return conn.execute(sa.select(table).where(*criteria)).all()


def _case_claim_against_submission(hub: _Hub, *, claim_first: bool, row_lock_alone: bool) -> None:
    """A claim against a delivery submission's capture, each naming another branch for one repository: both complete,
    and the chunk holds one target, the first writer's, which the second reads back instead of inserting its own.

    Admission never lets a chunk be claimable and in the delivery line at once, so the submission side runs the capture
    step of ``FlowLineReconciler.submit`` in a unit locking the chunk, as that verb does."""
    from winter_fleet.hub.domain.execution.claim import ClaimService
    from winter_fleet.hub.domain.projects.targets import BranchTarget, ChunkTargetCapture
    from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore

    world = hub.world
    chunk, runner_id = world.chunk(), world.runner()
    repository = RepositoryRecordStore(hub.scoped(world.tenant)).resolve("acme-widget")
    if repository is None:
        raise RuntimeError("the fixture repository is not stored")
    submitted = BranchTarget(repository.repository_id, "submitted", inherited=True)

    def claim() -> object:
        return world.get(ClaimService).claim(
            chunk, world.graph, runner_id=runner_id, workspace_id="w1", environment_ids=["e"]
        )

    def submission() -> object:
        with hub.unit(world.tenant).begin() as unit:
            locked = unit.lock_chunks([chunk.chunk_id])
            captured = world.get(ChunkTargetCapture).capture(
                chunk.chunk_id, [submitted], at=_CLOCK.now(), transaction=locked
            )
            return captured[repository.repository_id].base_branch

    pair = (claim, submission) if claim_first else (submission, claim)
    answers = _race(hub, *pair, wrote=s.chunk_repository_targets, beneath=s.chunks if row_lock_alone else None)
    claimed, captured = answers if claim_first else reversed(answers)
    winner = repository.fields.base_branch if claim_first else submitted.base_branch
    _expect(not isinstance(claimed, BaseException), "the claim to land", claimed)
    _expect(captured == winner, f"the submission to read back {winner}", captured)
    held = [row.base_branch for row in world.rows(s.chunk_repository_targets, chunk_id=chunk.chunk_id)]
    _expect(held == [winner], f"one captured target on {winner}", held)
    _expect(len(world.rows(s.route_created, chunk_id=chunk.chunk_id)) == 1, "one route")


def _case_two_adoptions(hub: _Hub, *, update_alone: bool) -> None:
    """Two hosts adopting one runner: the first holds it, and the second is refused ``RunnerAlreadyHosted``."""
    from winter_fleet.hub.domain.runners.host import RunnerAlreadyHosted
    from winter_fleet.hub.domain.runners.host_enrollment import HostEnrollmentService

    world = hub.world
    runner_id, winner, loser = world.runner(), world.host(), world.host()
    adopt = world.get(HostEnrollmentService).adopt
    adopted, refused = _race(
        hub,
        lambda: adopt(winner, [runner_id], by="proof"),
        lambda: adopt(loser, [runner_id], by="proof"),
        wrote=s.runner_registrations,
        beneath=s.runner_registrations if update_alone else None,
    )
    _expect(adopted == (runner_id,), "the first adoption to land", adopted)
    _expect(isinstance(refused, RunnerAlreadyHosted), "the second to be refused RunnerAlreadyHosted", refused)
    held_by = [row.host_id for row in world.rows(s.runner_registrations, runner_id=runner_id)]
    _expect(held_by == [winner.host_id], "the runner under the first host alone", held_by)


def _case_two_hosts_one_name(hub: _Hub) -> None:
    """Two adds of one host name, which the tenant row alone orders: one lands, the other is refused
    ``HostNameTaken``."""
    from winter_fleet.hub.domain.runners.host import HostNameTaken
    from winter_fleet.hub.domain.runners.host_enrollment import AddedHost, HostEnrollmentService

    world = hub.world
    name = world.fresh("named")
    add = partial(world.get(HostEnrollmentService).add, name, by="proof")
    added, refused = _race(hub, add, add, wrote=s.hosts)
    _expect(isinstance(added, AddedHost), "the first add to land", added)
    _expect(isinstance(refused, HostNameTaken), "the second to be refused HostNameTaken", refused)
    _expect(len(world.rows(s.hosts, name=name)) == 1, "one host of the name")


def _case_host_fact_pushes(hub: _Hub, *, missed: bool) -> None:
    """Two overlapping pushes of one host's facts for one subscription, which the tenant row alone orders. With no row
    yet, seq 1 inserts and the waiting seq 2 refreshes that row. With one, seq 4 refreshes it and the waiting seq 3 is
    answered already applied. One row stands throughout, at the highest seq, and so does the mark."""
    from tests.support.pushed_facts import pushed_fact
    from winter_fleet.foundation.fact_kinds import (
        EXTERNAL_SUBSCRIPTION_USAGE_MISSED,
        EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED,
    )
    from winter_fleet.hub.domain.execution.host_facts import HostFactIngestResult, HostFactIngestService
    from winter_fleet.hub.domain.runners.host import IReadHostRegistry

    world = hub.world
    host = world.host()
    table = s.host_external_usage_misses if missed else s.host_external_usage
    kind = EXTERNAL_SUBSCRIPTION_USAGE_MISSED if missed else EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED
    stamp = "missed_at" if missed else "sampled_at"

    def at(seq: int) -> datetime:
        return _CLOCK.now() + timedelta(minutes=seq)

    def push(seq: int) -> Callable[[], object]:
        payload: dict[str, object] = {"slug": "anthropic", "name": "Anthropic", stamp: at(seq).isoformat()}
        payload |= {"reason": "credential_lapsed"} if missed else {"windows": []}
        fact = pushed_fact(seq, kind, payload)
        return lambda: world.get(HostFactIngestService).ingest(host, [fact])

    def seqs(answer: object) -> object:
        return (answer.applied, answer.already_applied) if isinstance(answer, HostFactIngestResult) else answer

    rounds: tuple[tuple[int, int, tuple[list[int], list[int]]], ...] = ((1, 2, ([2], [])), (4, 3, ([], [3])))
    for first, second, answered in rounds:
        newest = max(first, second)
        landed, waited = _race(hub, push(first), push(second), wrote=table)
        _expect(seqs(landed) == ([first], []), f"seq {first} to apply", landed)
        _expect(seqs(waited) == answered, f"seq {second} to answer {answered}", waited)
        stored = [getattr(row, stamp) for row in world.rows(table, host_id=host.host_id)]
        _expect(stored == [at(newest)], f"one row, from seq {newest}", stored)
        mark = world.get(IReadHostRegistry).high_water(host.host_id)
        _expect(mark == newest, f"the mark at {newest}", mark)


@dataclass(frozen=True)
class _Slugged:
    """A slugged kind's authoring verbs and tables, for the races its slug moves share with every other kind."""

    create: Callable[[str], Any]
    move: Callable[[Any, str], Any]
    records: sa.Table
    former: sa.Table
    id_column: str
    taken: type[Exception]


def _slugged_projects(world: _World) -> _Slugged:
    from tests.support.scaffolding import OP
    from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
    from winter_fleet.hub.domain.projects.model import ProjectEdit, ProjectSlugTaken

    authoring = world.get(ProjectAuthoring)
    return _Slugged(
        create=lambda slug: authoring.create(slug, None, OP),
        move=lambda record, slug: authoring.edit(record, ProjectEdit(slug=slug), OP),
        records=s.projects,
        former=s.project_former_slugs,
        id_column="project_id",
        taken=ProjectSlugTaken,
    )


def _slugged_work_sources(world: _World) -> _Slugged:
    """Each work source names a forge and credential of its own, so two edits share no key their units declare."""
    from tests.support.scaffolding import OP, seed_forge, seed_token_credential
    from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
    from winter_fleet.hub.domain.config.work_sources import WorkSourceEdit, WorkSourceFields, WorkSourceSlugTaken

    authoring = world.get(ConfigAuthoring)

    def create(slug: str) -> object:
        forge_id = seed_forge(world.hub.engine, f"http://{slug}.fixture")
        credential = seed_token_credential(world.hub.engine, authoring, forge_id, f"token-{slug}")
        fields = WorkSourceFields(
            provider="github",
            locator=f"fixture/{slug}",
            forge_id=forge_id,
            annotate=False,
            credential_id=credential.credential_id,
        )
        return authoring.create_work_source(slug, None, fields, OP)

    return _Slugged(
        create=create,
        move=lambda record, slug: authoring.edit_work_source(record, WorkSourceEdit(slug=slug), OP),
        records=s.work_sources,
        former=s.work_source_former_slugs,
        id_column="work_source_id",
        taken=WorkSourceSlugTaken,
    )


def _case_two_moves_onto_one_slug(hub: _Hub, kind: Callable[[_World], _Slugged], *, unique_key_alone: bool) -> None:
    """Two records moving onto one slug a third left: the first takes it, the second is refused its kind's slug-taken
    error and keeps its own slug, and the slug is no record's former one. Beneath the tenant row the two meet at the
    third's former-slug row, and the records table's unique key refuses the second."""
    world = hub.world
    slugged = kind(world)
    wanted, left = world.fresh("wanted"), world.fresh("left")
    slugged.move(slugged.create(wanted), world.fresh("elsewhere"))
    winner, loser = slugged.create(left), slugged.create(world.fresh("kept"))
    moved, refused = _race(
        hub,
        lambda: slugged.move(winner, wanted),
        lambda: slugged.move(loser, wanted),
        wrote=slugged.records,
        beneath=slugged.former if unique_key_alone else None,
    )
    _expect(not isinstance(moved, BaseException), "the first move to land", moved)
    _expect(isinstance(refused, slugged.taken), f"the second to be refused {slugged.taken.__name__}", refused)
    key = slugged.id_column
    for record, slug in ((winner, wanted), (loser, loser.slug)):
        stored = [row.slug for row in world.rows(slugged.records, **{key: getattr(record, key)})]
        _expect(stored == [slug], f"the record at {slug}", stored)
    _expect(not world.rows(slugged.former, slug=wanted), "no former-slug row for the slug taken")
    answering = [getattr(row, key) for row in world.rows(slugged.former, slug=left)]
    _expect(answering == [getattr(winner, key)], "the slug the first left to answer to it", answering)


def _case_a_move_onto_a_slug_being_left(hub: _Hub, kind: Callable[[_World], _Slugged]) -> None:
    """One record leaving a slug another moves onto: both land, and the former-slug row the first recorded is gone, so
    the slug names the second alone."""
    world = hub.world
    slugged = kind(world)
    slug, moved_to = world.fresh("handed"), world.fresh("onward")
    leaver, taker = slugged.create(slug), slugged.create(world.fresh("taker"))
    answers = _race(
        hub, lambda: slugged.move(leaver, moved_to), lambda: slugged.move(taker, slug), wrote=slugged.records
    )
    _expect(not any(isinstance(answer, BaseException) for answer in answers), "both moves to land", answers)
    key = slugged.id_column
    holders = [getattr(row, key) for row in world.rows(slugged.records, slug=slug)]
    _expect(holders == [getattr(taker, key)], "the second record to hold the slug", holders)
    _expect(not world.rows(slugged.former, slug=slug), "no former-slug row for a slug in use")


def _case_ingest_against_unlink(hub: _Hub, *, ingest_first: bool, key_alone: bool) -> None:
    """An ingest against the unlink of its source, both on the project's source-links key. The ingest first: its chunk
    lands, then the unlink. The unlink first: the ingest, which chose its project while the link stood, is refused
    ``IngestSourceNotLinked`` and mints nothing."""
    from tests.support.scaffolding import OP, link_project, seed_fake_work_sources
    from winter_fleet.hub.domain.chunk.ingest import IngestService, IngestSourceNotLinked
    from winter_fleet.hub.domain.config.work_sources import WorkSourceId
    from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
    from winter_fleet.hub.domain.projects.links import IReadProjectLinks

    world = hub.world
    project_id, source = world.project(), WorkSourceId(world.fresh("source"))
    seed_fake_work_sources(hub.engine, [source], tmp_path=hub.root, link=False)
    link_project(hub.engine, project=project_id, source=source)
    links = world.get(IReadProjectLinks)
    link = links.source_link(project_id, source)
    if link is None:
        raise RuntimeError("the source link is not stored")

    def ingest() -> object:
        return world.get(IngestService).ingest([WorkRef(source, "1")], graph=world.graph, project=project_id)

    def unlink() -> object:
        return world.get(ProjectAuthoring).unlink_source(link, OP)

    answers = _race(
        hub,
        *((ingest, unlink) if ingest_first else (unlink, ingest)),
        wrote=s.chunks if ingest_first else s.project_source_links,
        beneath=s.keyed_locks if key_alone else None,
    )
    ingested, unlinked = answers if ingest_first else reversed(answers)
    _expect(not isinstance(unlinked, BaseException), "the unlink to land", unlinked)
    stored = links.source_link(project_id, source)
    _expect(stored is not None and not stored.linked, "the source to stand unlinked", stored)
    minted = [row.chunk_id for row in world.rows(s.chunks, project_id=project_id)]
    if ingest_first:
        _expect(minted == [ingested], "the ingest's one chunk", minted, ingested)
    else:
        _expect(isinstance(ingested, IngestSourceNotLinked), "a refusal IngestSourceNotLinked", ingested)
        _expect(not minted, "no chunk", minted)


def _case_two_base_branch_edits(hub: _Hub, *, compare_and_set_alone: bool) -> None:
    """Two edits of one link's base branch from one revision: the first lands, the second is refused
    ``ConfigRevisionConflict`` naming the revision the first left."""
    from tests.support.scaffolding import OP, link_project
    from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
    from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
    from winter_fleet.hub.domain.projects.links import IReadProjectLinks

    world = hub.world
    project_id = world.project()
    link_project(hub.engine, project=project_id, repository="acme-widget")
    (link,) = world.get(IReadProjectLinks).repositories_of(project_id)
    edit = world.get(ProjectAuthoring).set_base_branch
    edited, refused = _race(
        hub,
        lambda: edit(link, "winner", OP),
        lambda: edit(link, "loser", OP),
        wrote=s.project_repository_links,
        beneath=s.project_repository_links if compare_and_set_alone else None,
    )
    _expect(not isinstance(edited, BaseException), "the first edit to land", edited)
    _expect(
        isinstance(refused, ConfigRevisionConflict) and refused.current == link.revision + 1,
        "the second to be refused ConfigRevisionConflict at the first's revision",
        refused,
    )
    stored = [(row.base_branch, row.revision) for row in world.rows(s.project_repository_links, project_id=project_id)]
    _expect(stored == [("winner", link.revision + 1)], "the first edit alone", stored)


def _case_two_claims_of_one_chunk(hub: _Hub, *, row_lock_alone: bool) -> None:
    """Two runners claiming one ready chunk, the second having read it claimable before it waits: the first claims it,
    the second is refused, and the chunk holds one route and one live ``step_starts`` row — the first claim's."""
    from winter_fleet.hub.domain.execution.claim import ClaimService

    world = hub.world
    chunk = world.chunk()

    def claim(runner_id: str) -> Callable[[], object]:
        return partial(
            world.get(ClaimService).claim,
            chunk,
            world.graph,
            runner_id=runner_id,
            workspace_id="w1",
            environment_ids=["e"],
        )

    first, second = _race(
        hub,
        claim(world.runner()),
        claim(world.runner()),
        wrote=s.step_starts,
        beneath=s.chunks if row_lock_alone else None,
    )
    _expect(not isinstance(first, BaseException), "the first claim to land", first)
    routes = world.rows(s.route_created, chunk_id=chunk.chunk_id)
    _expect(len(routes) == 1, "one route", routes, second)
    live = [row for row in world.rows(s.step_starts, chunk_id=chunk.chunk_id) if row.ended_at is None]
    _expect(
        [row.entered_by for row in live] == [f"claim:{routes[0].route_id}"], "one live start, the claim's", live, second
    )


def _case_two_decision_submissions(hub: _Hub, *, row_lock_alone: bool) -> None:
    """One gate submitted twice, the second having read no decision before it waits: both answer parked, and only the
    first writes a decision."""
    from winter_fleet.foundation.node_steps import ApplyOutcome
    from winter_fleet.hub.domain.execution.decisions import DecisionService, DecisionSubmitResult
    from winter_fleet.hub.domain.execution.submissions import GateSubmission

    world = hub.world
    chunk, runner_id = world.leased()
    (build,) = [node for node in world.graph.nodes if node.name == "build"]
    gate = GateSubmission(from_node_id=build.node_id, epoch=1, runner_id=runner_id)
    submit = partial(world.get(DecisionService).submit, chunk, world.graph, gate)
    answers = _race(hub, submit, submit, wrote=s.decisions, beneath=s.chunks if row_lock_alone else None)
    written: list[str | None] = []
    for answer in answers:
        if not isinstance(answer, DecisionSubmitResult) or answer.outcome is not ApplyOutcome.PARKED_AT_GATE:
            raise RuntimeError(f"expected both submissions to park: {answers!r}")
        written.append(answer.decision_id)
    stored = [row.decision_id for row in world.rows(s.decisions, chunk_id=chunk.chunk_id)]
    _expect(written[1] is None and stored == [written[0]], "the first's decision alone", written, stored)


def _case_question_against_stop(hub: _Hub, *, ask_first: bool, row_lock_alone: bool) -> None:
    """A question asked on a chunk being stopped. The ask first: the question lands, then the stop. The stop first: the
    ask reads the stop under the chunk's lock and is rejected, writing no question."""
    from tests.support.pushed_facts import pushed_fact
    from winter_fleet.foundation.fact_kinds import QUESTION_ASKED
    from winter_fleet.hub.domain.execution.facts import FactIngestResult, FactIngestService
    from winter_fleet.hub.domain.operations.stop import StopService

    world = hub.world
    chunk, runner_id = world.leased()
    question = {"chunk_id": chunk.chunk_id, "question_id": world.fresh("qn"), "epoch": 1, "question": "which?"}
    fact = pushed_fact(2, QUESTION_ASKED, question)

    def ask() -> object:
        return world.get(FactIngestService).ingest(runner_id, [fact])

    def stop() -> object:
        return world.get(StopService).stop(chunk, by="proof")

    answers = _race(
        hub,
        *((ask, stop) if ask_first else (stop, ask)),
        wrote=s.questions if ask_first else s.chunk_stopped,
        beneath=s.chunks if row_lock_alone else None,
    )
    asked, stopped = answers if ask_first else reversed(answers)
    _expect(not isinstance(stopped, BaseException), "the stop to land", stopped)
    _expect(len(world.rows(s.chunk_stopped, chunk_id=chunk.chunk_id)) == 1, "one stop")
    landed = (asked.applied, asked.rejected) if isinstance(asked, FactIngestResult) else asked
    _expect(landed == (([2], []) if ask_first else ([], [2])), "the ask to land only before the stop", asked)
    _expect(len(world.rows(s.questions, chunk_id=chunk.chunk_id)) == int(ask_first), "a question only if it landed")


def _case_two_admins_removing_each_other(hub: _Hub) -> None:
    """A tenant's only two admins each removing the other, on the identity lock: the first removal lands, the second is
    refused ``LastAdmin``, and one admin is left."""
    from tests.support.scaffolding import seed_user
    from winter_fleet.auth_core import Role
    from winter_fleet.hub.api.auth_session import in_tenant
    from winter_fleet.hub.auth.grants import IReadTenantGrants, LastAdmin
    from winter_fleet.hub.auth.memberships import IReadMembershipRepository, TenantMembers
    from winter_fleet.hub.auth.models import User
    from winter_fleet.hub.auth.service import principal

    world = hub.world
    harness, tenant = world.harness, world.tenant
    members, grants = harness.resolve_hub(TenantMembers), harness.resolve_hub(IReadTenantGrants)
    one, other = (seed_user(harness, username=world.fresh("admin"), role=Role.ADMIN) for _ in range(2))

    def removing(actor: User, subject: User) -> Callable[[], object]:
        person = principal(actor, tenant=None, role=None, hub_admin=False)
        acting = in_tenant(person, tenant, grants.grants_of(tenant, actor.user_id))
        return partial(members.change, actor=acting, subject=members.member(subject, tenant=tenant), to_role=None)

    removed, refused = _race(
        hub, removing(one, other), removing(other, one), wrote=s.membership_facts, opens_on=s.hub_locks
    )
    _expect(getattr(removed, "role", one) is None, "the first removal to land", removed)
    _expect(isinstance(refused, LastAdmin), "the second to be refused LastAdmin", refused)
    left = harness.resolve_hub(IReadMembershipRepository).members(tenant)
    admins = [m.user_id for m in left if m.role is Role.ADMIN]
    _expect(admins == [one.user_id], "the first admin alone to be left", admins)


def _case_named_lease(hub: _Hub, *, key_alone: bool) -> None:
    from winter_fleet.hub.domain.leases.model import Held, lease_lock
    from winter_fleet.hub.domain.leases.service import NamedLeases
    from winter_fleet.hub.store.internal.named_lease_store import NamedLeaseStore

    store = hub.scoped(hub.world.tenant)
    transactions = tx.HubTransactions(store)
    leases = NamedLeases(NamedLeaseStore(store), transactions, _CLOCK)
    name = hub.world.fresh("lease")
    ttl = timedelta(minutes=1)

    def take(holder: str) -> Held | None:
        with transactions.begin() as unit:
            return leases.take(name, holder, ttl, transaction=unit.lock_set(keys=[lease_lock(name)]))

    first, second = _race(
        hub,
        partial(take, "a"),
        partial(take, "b"),
        wrote=s.named_leases,
        beneath=s.keyed_locks if key_alone else None,
    )
    if first != Held(1, _CLOCK.now() + ttl) or second is not None:
        raise AssertionError((first, second))


def _case_project_reorders(hub: _Hub, *, key_alone: bool) -> None:
    from tests.support.scaffolding import ingest, link_project
    from winter_fleet.hub.domain.chunk.ports.queue import QueueList
    from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
    from winter_fleet.hub.domain.operations.queue import QueueService, RankedOrder

    world = hub.world
    left, right = world.project(), world.project()
    for project in (left, right):
        link_project(hub.engine, project=project, source="default")
    ids = [
        ingest(world.harness, [{"source": "default", "ref": world.fresh("rank")}], project=project)
        for project in (left, right, left, right)
    ]
    records = world.get(IReadChunkRecordRepository).get_many(ids)
    service = world.get(QueueService)
    service.reorder(QueueList.READY, [records[key] for key in ids])
    answers = _race(
        hub,
        lambda: service.reorder(QueueList.READY, [records[ids[2]]], projects=frozenset({left})),
        lambda: service.reorder(QueueList.READY, [records[ids[3]]], projects=frozenset({right})),
        wrote=s.queue_positions,
        beneath=s.keyed_locks if key_alone else None,
    )
    _expect(all(isinstance(answer, RankedOrder) for answer in answers), "both reorders to commit", answers)
    response = world.harness.client.get("/api/queue")
    order = [entry["chunk_id"] for entry in response.json()["entries"]]
    _expect(order[:4] == ids[2:] + ids[:2], "both projects reversed in their own places", order)


def _write_races() -> dict[str, Callable[[_Hub], None]]:
    """The races of two production verbs, by name. A pair a narrower lock also orders runs a second time on that lock
    alone, the tenant row left unlocked."""
    cases: dict[str, Callable[[_Hub], None]] = {}

    def add(name: str, case: Callable[..., None], narrower: tuple[str, str] | None = None, **fixed: object) -> None:
        if narrower is None:
            cases[name] = partial(case, **fixed)
            return
        flag, lock = narrower
        cases[name] = partial(case, **fixed, **{flag: False})
        cases[f"{name}, on {lock} alone"] = partial(case, **fixed, **{flag: True})

    chunk_row = ("row_lock_alone", "the chunk row")
    add("two takes of one named lease", _case_named_lease, ("key_alone", "the name key"))
    add("claim, then submission capture", _case_claim_against_submission, chunk_row, claim_first=True)
    add("submission capture, then claim", _case_claim_against_submission, chunk_row, claim_first=False)
    add("two claims of one chunk", _case_two_claims_of_one_chunk, chunk_row)
    add("two adoptions of one runner", _case_two_adoptions, ("update_alone", "the conditional update"))
    add("two adds of one host name", _case_two_hosts_one_name)
    add("two pushes of a host's samples", _case_host_fact_pushes, missed=False)
    add("two pushes of a host's misses", _case_host_fact_pushes, missed=True)
    links_key = ("key_alone", "the source-links key")
    add("ingest, then unlink", _case_ingest_against_unlink, links_key, ingest_first=True)
    add("unlink, then ingest", _case_ingest_against_unlink, links_key, ingest_first=False)
    add("two base-branch edits", _case_two_base_branch_edits, ("compare_and_set_alone", "the compare-and-set"))
    add("one decision submitted twice", _case_two_decision_submissions, chunk_row)
    add("two admins removing each other", _case_two_admins_removing_each_other)
    add("ask, then stop", _case_question_against_stop, chunk_row, ask_first=True)
    add("stop, then ask", _case_question_against_stop, chunk_row, ask_first=False)
    for label, kind in (("project", _slugged_projects), ("work-source", _slugged_work_sources)):
        unique_key = ("unique_key_alone", "the unique key")
        add(f"two {label} moves onto one slug", _case_two_moves_onto_one_slug, unique_key, kind=kind)
        add(f"a {label} move onto a slug being left", _case_a_move_onto_a_slug_being_left, kind=kind)
    add("disjoint project reorders", _case_project_reorders, ("key_alone", "the ranking key"))
    return cases


_MIGRATED_CASES: dict[str, Callable[[_Hub], None]] = {
    "duplicate shell completion": _case_duplicate_shell_completion,
    **_write_races(),
    "check definitions race": _case_check_definitions,
    "egress pass then reset": _case_egress_pass_then_reset,
    "egress queued resets": _case_egress_queued_resets,
    "closed tenant, write holds then close": _case_closed_tenant_write_holds,
    "closed tenant, close holds then write": _case_closed_tenant_close_holds,
    "two closes of the last two open tenants": _case_two_closes_last_tenants,
    "drain under foreign keys": _case_drain_under_foreign_keys,
    "different keyed locks do not exclude": _case_different_keys_do_not_exclude,
}


def _run_migrated_cases(url: str) -> list[str]:
    """Run the cases that need the migrated hub schema; the names of those that failed."""
    from tests.support.migrations.store_backends import postgres_database

    failed: list[str] = []
    with tempfile.TemporaryDirectory() as root, postgres_database(url, prefix="uow") as database:
        Migrations(HubConfig(root=Path(root), db_url=database), _CLOCK).runner.upgrade("head")
        engine = sa.create_engine(database, connect_args={"options": "-c lock_timeout=7000 -c statement_timeout=9000"})
        try:
            hub = _Hub(engine, Path(root))
            for name, case in _MIGRATED_CASES.items():
                try:
                    case(hub)
                except Exception as exc:
                    print(f"FAIL {name}: {exc!r}")
                    failed.append(name)
                else:
                    print(f"PASS {name}: migrated schema")
        finally:
            engine.dispose()
    return failed


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    url = os.environ.get("BLIZZARD_UOW_POSTGRES_URL")
    if not url:
        raise RuntimeError("BLIZZARD_UOW_POSTGRES_URL must name a disposable-capable Postgres server")
    from tests.support.migrations.store_backends import postgres_database

    signal.alarm(300)
    with postgres_database(url, prefix="uow") as database:
        engine = sa.create_engine(database, connect_args={"options": "-c lock_timeout=7000 -c statement_timeout=9000"})
        try:
            with engine.begin() as conn:
                # Minimal scratch tables retain the exact columns used by the guards and locks.
                conn.execute(sa.text("CREATE TABLE tenants (tenant_id text PRIMARY KEY, name text NOT NULL)"))
                conn.execute(sa.text("CREATE TABLE tenant_deletions (tenant_id text PRIMARY KEY)"))
                conn.execute(
                    sa.text(
                        "CREATE TABLE chunks (tenant_id text NOT NULL, chunk_id text NOT NULL, "
                        "PRIMARY KEY (tenant_id, chunk_id))"
                    )
                )
                conn.execute(
                    sa.text(
                        "CREATE TABLE keyed_locks (tenant_id text NOT NULL, namespace text NOT NULL, "
                        "key text NOT NULL, PRIMARY KEY (tenant_id, namespace, key))"
                    )
                )
                conn.execute(sa.text("INSERT INTO tenants VALUES (:tenant, 'proof')"), {"tenant": _TENANT})
                conn.execute(
                    sa.text("INSERT INTO chunks VALUES (:tenant, 'a'), (:tenant, 'b'), (:tenant, 'c'), (:tenant, 'd')"),
                    {"tenant": _TENANT},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO keyed_locks VALUES (:tenant, 'cadence_errand', 'a'), (:tenant, 'work_ref', 'b')"
                    ),
                    {"tenant": _TENANT},
                )
            _run_pair(engine, kind="chunks", production_guard=False)
            _run_pair(engine, kind="keys", production_guard=False)
            _run_pair(engine, kind="chunks", production_guard=True)
            _run_pair(engine, kind="dependency group, then release", production_guard=True)
            for kind in _LOCK_SETS:
                _run_pair(engine, kind=kind, production_guard=False)
        finally:
            engine.dispose()
    failed = _run_migrated_cases(url)
    if failed:
        raise SystemExit(f"FAILED: {', '.join(failed)}")


if __name__ == "__main__":
    main()
