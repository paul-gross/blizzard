"""The opaque hub unit's lifetime, lock declaration and statement accounting."""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from structlog import get_logger

from tests.support.chunk_stores import build_chunk_stores
from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    connection_checkouts,
    hub_store_connections,
    migrate_to,
    seed_chunk_record,
    seed_graph,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import GraduationError, TransactionMisuse
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store import transactions as tx
from winter_fleet.hub.store.borrowed import BorrowedConnections, PinnedConnections
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreErrorFactory
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId


@pytest.fixture
def store(tmp_path: Path) -> Iterator[ScopedConnections]:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'uow.db'}")
    s.tenants.create(engine)
    s.tenant_deletions.create(engine)
    s.keyed_locks.create(engine)
    with engine.begin() as conn:
        conn.execute(sa.insert(s.tenants).values(tenant_id="t", name="t", created_at=datetime.now(UTC), created_by="u"))
    yield HubStoreConnections(engine, HubStoreErrorFactory(get_logger("test"))).scoped(StoreScope(TenantId("t")))
    engine.dispose()


def test_commit_and_rollback(store: ScopedConnections) -> None:
    service = tx.HubTransactions(store)
    with service.begin() as unit:
        conn = tx.connection_for(store, unit)
        conn.execute(store.insert(s.keyed_locks).values(namespace="n", key="committed"))
    with pytest.raises(ValueError), service.begin() as unit:
        conn = tx.connection_for(store, unit)
        conn.execute(store.insert(s.keyed_locks).values(namespace="n", key="rolled-back"))
        raise ValueError("abort")
    with store.read("test") as conn:
        assert conn.execute(store.select(s.keyed_locks, s.keyed_locks.c.key)).scalars().all() == ["committed"]


def test_graduation_counts_borrowed_statements_and_rejects_reuse(store: ScopedConnections) -> None:
    service = tx.HubTransactions(store)
    with service.begin() as unit:
        conn = tx.connection_for(store, unit)
        borrowed = PinnedConnections(conn, store.errors).scoped(store.scope)
        snapshot = BorrowedConnections(conn, store.errors).scoped(store.scope)
        with pytest.raises(TransactionMisuse):
            tx.connection_for(snapshot, unit)
        with pytest.raises(TransactionMisuse):
            tx.connection_for(borrowed, unit)
        with borrowed.read("borrowed") as read:
            read.execute(sa.select(1))
        with pytest.raises(GraduationError):
            unit.lock_chunks(["a"])
    with service.begin() as unit:
        locked = unit.lock_keys(LockNamespace.FLOW, ["a"])
        with pytest.raises(GraduationError):
            locked.lock_keys(LockNamespace.FLOW, ["b"])
        with pytest.raises(TransactionMisuse):
            tx.connection_for(store, unit)
        assert tx.connection_for(store, locked, key=LockKey(LockNamespace.FLOW, "a")) is not None
        with pytest.raises(TransactionMisuse):
            tx.connection_for(store, locked, key=LockKey(LockNamespace.FLOW, "b"))
    with pytest.raises(TransactionMisuse):
        tx.connection_for(store, locked)


#: Two real namespaces sorting as "a" before "z" — the order the lock set takes them in.
ERRAND, WORK = LockNamespace.CADENCE_ERRAND, LockNamespace.WORK_REF


def test_lock_set_is_sorted_and_scope_is_checked(store: ScopedConnections, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def record_chunk_lock(conn: sa.Connection, chunk: str) -> None:
        calls.append(("chunk", chunk))

    def record_key_locks(conn: sa.Connection, namespace: LockNamespace, keys: Sequence[str]) -> None:
        calls.append((namespace, *keys))

    monkeypatch.setattr(tx, "lock_chunk_row", record_chunk_lock)
    monkeypatch.setattr(tx, "lock_keys", record_key_locks)
    engine = store._engine  # pyright: ignore[reportPrivateUsage]  # no public engine accessor; the test needs separate seams over it
    same = HubStoreConnections(engine, store.errors).scoped(store.scope)
    other = HubStoreConnections(engine, store.errors).scoped(StoreScope(TenantId("other")))
    with tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_set(
            chunks=["b", "a", "b"], keys=[LockKey(WORK, "a"), LockKey(ERRAND, "z"), LockKey(ERRAND, "a")]
        )
        assert calls == [("chunk", "a"), ("chunk", "b"), (ERRAND, "a"), (ERRAND, "z"), (WORK, "a")]
        assert tx.connection_for(store, locked, chunk="a") is not None
        assert tx.connection_for(same, locked, chunk="a") is not None
        with pytest.raises(TransactionMisuse):
            tx.connection_for(store, locked, chunk="missing")
        with pytest.raises(TransactionMisuse):
            tx.connection_for(other, locked)


def test_real_repositories_share_commit_and_rollback(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=now)
    store = hub_store_connections(engine)
    chunks = build_chunk_stores(store, FixedClock(now))
    for chunk_id in ("ch_a", "ch_b", "ch_c"):
        seed_chunk_record(chunks, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=now))
    with chunk_unit(store, ["ch_a", "ch_b", "ch_c"], keys=[DEPENDENCIES_LOCK]) as locked:
        chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
        chunks.dependencies.declare("ch_a", "ch_c", by="test", at=now, transaction=locked)
    service = tx.HubTransactions(store)
    with pytest.raises(ValueError), service.begin() as unit:
        locked = unit.lock_set(keys=[DEPENDENCIES_LOCK])
        assert chunks.record.get("ch_a", transaction=locked) is not None
        assert chunks.facts.load_facts("ch_a", transaction=locked) is not None
        assert chunks.dependencies.release("ch_a", "ch_b", by="test", at=now, transaction=locked) is not None
        assert len(chunks.dependencies.standing_edges_for("ch_a", transaction=locked)) == 1
        raise ValueError("abort")
    assert len(chunks.dependencies.standing_edges_for("ch_a")) == 2
    with service.begin() as unit:
        locked = unit.lock_set(keys=[DEPENDENCIES_LOCK])
        assert chunks.dependencies.release("ch_a", "ch_b", by="test", at=now, transaction=locked) is not None
        assert chunks.dependencies.release("ch_a", "ch_c", by="test", at=now, transaction=locked) is not None
    assert chunks.dependencies.standing_edges_for("ch_a") == []


def test_locked_decision_requires_both_chunk_locks(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=now)
    store = hub_store_connections(engine)
    chunks = build_chunk_stores(store, FixedClock(now))
    for chunk_id in ("ch_a", "ch_b"):
        seed_chunk_record(chunks, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=now))
    service = tx.HubTransactions(store)
    with service.begin() as unit:
        locked = unit.lock_set(chunks=["ch_a"], keys=[DEPENDENCIES_LOCK])
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
    with service.begin() as unit:
        locked = unit.lock_set(chunks=["ch_b", "ch_a"], keys=[DEPENDENCIES_LOCK])
        chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
    assert len(chunks.dependencies.standing_edges_for("ch_a")) == 1
    engine.dispose()


def _declare_fixture(tmp_path: Path) -> tuple[Any, Any, Any, datetime]:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=now)
    store = hub_store_connections(engine)
    chunks = build_chunk_stores(store, FixedClock(now))
    for chunk_id in ("ch_a", "ch_b"):
        seed_chunk_record(chunks, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=now))
    return engine, store, chunks, now


def test_declare_refuses_a_token_locking_only_the_prerequisite(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    with tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_set(chunks=["ch_b"], keys=[DEPENDENCIES_LOCK])
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
    assert chunks.dependencies.standing_edges_for("ch_a") == []
    engine.dispose()


def test_declare_refuses_an_unlocked_token(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    with tx.HubTransactions(store).begin() as unit, pytest.raises(TransactionMisuse):
        chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=unit)
    assert chunks.dependencies.standing_edges_for("ch_a") == []
    engine.dispose()


def test_declare_refuses_another_scopes_token(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    other = HubStoreConnections(engine, store.errors).scoped(StoreScope(TenantId("other")))
    with tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_set(chunks=["ch_a", "ch_b"], keys=[DEPENDENCIES_LOCK])
        other_chunks = build_chunk_stores(other, FixedClock(now))
        with pytest.raises(TransactionMisuse):
            other_chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
    assert chunks.dependencies.standing_edges_for("ch_a") == []
    engine.dispose()


def test_declare_refuses_a_token_from_an_ended_unit(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    with tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_set(chunks=["ch_a", "ch_b"], keys=[DEPENDENCIES_LOCK])
    with pytest.raises(TransactionMisuse):
        chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
    assert chunks.dependencies.standing_edges_for("ch_a") == []
    engine.dispose()


def test_declare_in_a_unit_that_raises_leaves_no_standing_edge(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    with pytest.raises(ValueError), tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_set(chunks=["ch_a", "ch_b"], keys=[DEPENDENCIES_LOCK])
        chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
        raise ValueError("abort")
    assert chunks.dependencies.standing_edges_for("ch_a") == []
    engine.dispose()


def test_dependency_mutations_require_dependency_key(tmp_path: Path) -> None:
    engine, store, chunks, now = _declare_fixture(tmp_path)
    with tx.HubTransactions(store).begin() as unit:
        locked = unit.lock_chunks(["ch_a", "ch_b"])
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.declare("ch_a", "ch_b", by="test", at=now, transaction=locked)
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.release("ch_a", "ch_b", by="test", at=now, transaction=locked)
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.release_outgoing("ch_a", by="test", at=now, transaction=locked)
        with pytest.raises(TransactionMisuse):
            chunks.dependencies.record_fold([], grouped_into="ch_a", by="test", at=now, transaction=locked)
    engine.dispose()


def test_a_read_unit_runs_every_joined_read_on_one_connection(store: ScopedConnections) -> None:
    with tx.HubTransactions(store).begin() as unit:
        tx.connection_for(store, unit).execute(store.insert(s.keyed_locks).values(namespace="n", key="seen"))
    with (
        connection_checkouts(store.engine) as checkouts,
        tx.HubReadUnits(store).read() as unit,
        tx.connection_in(store, unit, "first") as first,
        tx.connection_in(store, unit, "second") as second,
    ):
        assert first is second
        assert first.execute(store.select(s.keyed_locks, s.keyed_locks.c.key)).scalars().all() == ["seen"]
    assert len(checkouts) == 1


def test_a_read_unit_refuses_a_write(store: ScopedConnections) -> None:
    with tx.HubReadUnits(store).read() as unit:
        with pytest.raises(TransactionMisuse):
            tx.connection_in(store, unit, "write", write=True)
        with pytest.raises(TransactionMisuse):
            tx.connection_for(store, cast(Any, unit))


def test_a_read_unit_token_is_refused_after_its_unit_closes(store: ScopedConnections) -> None:
    with tx.HubReadUnits(store).read() as unit:
        pass
    with pytest.raises(TransactionMisuse):
        tx.connection_in(store, unit, "late")


def test_a_read_unit_token_is_refused_by_another_store_scope(store: ScopedConnections) -> None:
    other = HubStoreConnections(store.engine, store.errors).scoped(StoreScope(TenantId("other")))
    with tx.HubReadUnits(store).read() as unit, pytest.raises(TransactionMisuse):
        tx.connection_in(other, unit, "elsewhere")
