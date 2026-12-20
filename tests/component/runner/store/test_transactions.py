"""The opaque runner unit's lifetime, lock declaration, coverage and statement accounting, through a test
participant, and the lease coverage of the real admission writes."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa

from tests.support.declaration_seeds import lease_locked
from tests.support.runner_fakes import FakeHub, make_store, runner_store_errors
from tests.support.scaffolding import capture_statements
from tests.support.shell_fixture import mint
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.unit_errors import GraduationError, TransactionMisuse
from winter_fleet.runner.store import schema as s
from winter_fleet.runner.store.errors import RunnerStoreError
from winter_fleet.runner.store.internal import transactions as tx
from winter_fleet.runner.store.internal.attachment_store import AttachmentStore
from winter_fleet.runner.store.internal.git_commit_declaration_store import GitCommitDeclarationStore
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION, RunnerStoreConnections
from winter_fleet.runner.store.store_files import runner_store_files
from winter_fleet.runner.transactions import (
    LockedRunnerTransaction,
    RunnerLockKey,
    RunnerReadTransaction,
    RunnerTransaction,
    host_settings_lock,
    runner_lock,
)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class _Participant:
    """A repository of one set of connections: a host-scoped record, and its runner's outbox."""

    store: RunnerStoreConnections

    def record_entry(self, key: str, *, transaction: RunnerTransaction | None = None) -> None:
        with tx.connection_in(self.store, transaction, "record_entry", write=True) as conn:
            conn.execute(
                self.store.insert(s.host_setting_entries).values(key=key, value=None, at_default=True, revision=1)
            )

    def entries(self, *, transaction: RunnerReadTransaction | None = None) -> list[str]:
        with tx.connection_in(self.store, transaction, "entries") as conn:
            stmt = self.store.select(s.host_setting_entries, s.host_setting_entries.c.key).order_by(
                s.host_setting_entries.c.key
            )
            return list(conn.execute(stmt).scalars())

    def enqueue(self, seq: int, *, lease: str, transaction: RunnerTransaction | None = None) -> None:
        with tx.connection_in(self.store, transaction, "enqueue", write=True) as conn:
            conn.execute(
                self.store.insert(s.outbound_buffer).values(
                    seq=seq, kind="test.fact", lease_id=lease, payload="{}", created_at=_NOW
                )
            )

    def record_under_lease(self, seq: int, *, lease: str, transaction: LockedRunnerTransaction) -> None:
        conn = tx.connection_for(self.store, transaction, lease=lease)
        conn.execute(
            self.store.insert(s.outbound_buffer).values(
                seq=seq, kind="test.fact", lease_id=lease, payload="{}", created_at=_NOW
            )
        )

    def record_under_key(self, name: str, *, key: RunnerLockKey, transaction: LockedRunnerTransaction) -> None:
        conn = tx.connection_for(self.store, transaction, key=key)
        conn.execute(
            self.store.insert(s.host_setting_entries).values(key=name, value=None, at_default=True, revision=1)
        )


@dataclass(frozen=True)
class _Host:
    """One store file holding a lease of each of two runners, and the connections and openers over it."""

    url: str
    engine: sa.Engine
    unbound: RunnerStoreConnections
    a: RunnerStoreConnections
    b: RunnerStoreConnections

    @property
    def units(self) -> tx.RunnerTransactions:
        return tx.RunnerTransactions(self.unbound, HostLockStore())

    def units_of(self, store: RunnerStoreConnections) -> tx.RunnerTransactions:
        return tx.RunnerTransactions(store, HostLockStore())

    def rows(self) -> dict[str, list[tuple[Any, ...]]]:
        """Every row of the tables a unit here can write."""
        with self.engine.connect().execution_options(**{RUNNER_UNSCOPED_OPTION: True}) as conn:
            return {
                table.name: sorted(tuple(row) for row in conn.execute(sa.select(table)))
                for table in (s.host_setting_entries, s.outbound_buffer, s.store_locks, s.leases)
            }


def _host(path: Path) -> _Host:
    url = f"sqlite:///{path}"
    engine = make_store(url).engine
    errors = runner_store_errors()
    unbound, a, b = (RunnerStoreConnections(engine, errors, runner_id) for runner_id in (None, "rn_a", "rn_b"))
    for store, lease_id in ((a, "lease_a1"), (a, "lease_a2"), (b, "lease_b")):
        with store.begin() as conn:
            conn.execute(store.insert(s.leases).values(lease_id=lease_id, chunk_id="ch", epoch=1, created_at=_NOW))
    return _Host(url, engine, unbound, a, b)


@pytest.fixture
def host(tmp_path: Path) -> Iterator[_Host]:
    built = _host(tmp_path / "host.db")
    yield built
    built.engine.dispose()


@contextmanager
def _refused(engine: sa.Engine, error: type[Exception] = TransactionMisuse) -> Generator[None, None, None]:
    """The block raises ``error`` having issued no statement."""
    with capture_statements(engine) as statements, pytest.raises(error):
        yield
    assert statements == []


def test_a_clean_exit_commits_and_a_call_without_a_unit_commits_alone(host: _Host) -> None:
    repository = _Participant(host.a)
    with host.units.begin() as unit:
        repository.record_entry("joined", transaction=unit)
        repository.enqueue(1, lease="lease_a1", transaction=unit)
    repository.record_entry("alone")
    assert repository.entries() == ["alone", "joined"]
    assert len(host.rows()["outbound_buffer"]) == 1


def test_a_raise_rolls_back_every_participant(host: _Host) -> None:
    before = host.rows()
    a, b = _Participant(host.a), _Participant(host.b)
    with pytest.raises(ValueError), host.units.begin() as unit:
        a.record_entry("host-scoped", transaction=unit)
        a.enqueue(1, lease="lease_a1", transaction=unit)
        b.enqueue(1, lease="lease_b", transaction=unit)
        raise ValueError("abort")
    assert host.rows() == before


def test_a_runner_scoped_and_a_host_scoped_write_roll_back_together(host: _Host) -> None:
    before = host.rows()
    with pytest.raises(ValueError), host.units_of(host.a).begin() as unit:
        _Participant(host.a).enqueue(1, lease="lease_a1", transaction=unit)
        _Participant(host.unbound).record_entry("host-scoped", transaction=unit)
        raise ValueError("abort")
    assert host.rows() == before


def test_another_runners_participant_joins_and_commits_its_own_rows(host: _Host) -> None:
    with host.units_of(host.a).begin() as unit:
        locked = unit.lock_set(leases=["lease_a1"])
        _Participant(host.b).enqueue(7, lease="lease_b", transaction=locked)
    assert [row[-1] for row in host.rows()["outbound_buffer"]] == ["rn_b"]


def test_a_token_the_runner_store_did_not_open_is_refused(host: _Host) -> None:
    foreign = cast(LockedRunnerTransaction, object())
    with _refused(host.engine):
        _Participant(host.a).record_entry("x", transaction=foreign)
    with _refused(host.engine):
        _Participant(host.a).entries(transaction=foreign)
    with _refused(host.engine):
        tx.connection_for(host.a, foreign)


@pytest.mark.parametrize("abort", [False, True])
def test_a_token_is_refused_after_its_unit_ends(host: _Host, abort: bool) -> None:
    held: list[RunnerTransaction] = []
    with pytest.raises(ValueError) if abort else nullcontext(), host.units_of(host.a).begin() as unit:
        held.append(unit.lock_set(leases=["lease_a1"]))
        if abort:
            raise ValueError("abort")
    before = host.rows()
    with _refused(host.engine):
        _Participant(host.a).record_entry("late", transaction=held[0])
    with _refused(host.engine):
        held[0].lock_set()
    assert host.rows() == before


def test_a_token_of_another_database_is_refused(host: _Host, tmp_path: Path) -> None:
    other = _host(tmp_path / "other.db")
    before = other.rows()
    with host.units.begin() as unit:
        with _refused(other.engine):
            _Participant(other.a).record_entry("x", transaction=unit)
        with host.units.read() as read, _refused(other.engine):
            _Participant(other.a).entries(transaction=read)
    assert other.rows() == before
    other.engine.dispose()


def test_the_unlocked_token_is_superseded_by_graduation(host: _Host) -> None:
    before = host.rows()
    with host.units.begin() as unit:
        unit.lock_set()
        with _refused(host.engine):
            _Participant(host.a).record_entry("x", transaction=unit)
        with _refused(host.engine):
            _Participant(host.a).entries(transaction=unit)
    assert host.rows() == before


def test_graduation_follows_no_statement_and_happens_once(host: _Host) -> None:
    before = host.rows()
    with host.units.begin() as unit:
        _Participant(host.a).entries(transaction=unit)
        with _refused(host.engine, GraduationError):
            unit.lock_set(keys=[host_settings_lock()])
    with host.units.begin() as unit:
        locked = unit.lock_set()
        with _refused(host.engine, GraduationError):
            locked.lock_set(keys=[host_settings_lock()])
        with _refused(host.engine, GraduationError):
            unit.lock_set()
    assert host.rows() == before


def test_keys_are_locked_in_rank_order_before_leases_in_id_order(host: _Host) -> None:
    with host.units_of(host.a).begin() as unit, capture_statements(host.engine) as statements:
        unit.lock_set(keys=[runner_lock("rn_a"), host_settings_lock()], leases=["lease_a2", "lease_a1"])
    taken = [
        parameters[1] if statement.startswith("UPDATE store_locks") else parameters[-1]
        for statement, parameters in statements
        if statement.startswith("UPDATE")
    ]
    assert taken == ["host_settings", "runner", "lease_a1", "lease_a2"]


def test_a_write_requires_the_unit_to_cover_its_lease_and_key(host: _Host) -> None:
    repository = _Participant(host.a)
    with host.units_of(host.a).begin() as unit:
        locked = unit.lock_set(keys=[runner_lock("rn_a")], leases=["lease_a1"])
        repository.record_under_lease(1, lease="lease_a1", transaction=locked)
        repository.record_under_key("covered", key=runner_lock("rn_a"), transaction=locked)
        with _refused(host.engine):
            repository.record_under_lease(2, lease="lease_a2", transaction=locked)
        with _refused(host.engine):
            repository.record_under_key("uncovered", key=runner_lock("rn_b"), transaction=locked)
    before = host.rows()
    with host.units_of(host.a).begin() as unit:
        with _refused(host.engine):
            repository.record_under_lease(3, lease="lease_a1", transaction=cast(LockedRunnerTransaction, unit))
        with _refused(host.engine):
            repository.record_under_key("x", key=runner_lock("rn_a"), transaction=cast(LockedRunnerTransaction, unit))
    assert host.rows() == before
    assert repository.entries() == ["covered"]


def test_the_host_opener_refuses_a_lease_lock_before_any_statement(host: _Host) -> None:
    before = host.rows()
    with host.units.begin() as unit:
        with _refused(host.engine):
            unit.lock_set(keys=[host_settings_lock()], leases=["lease_a1"])
        assert host.rows() == before
        unit.lock_set(keys=[host_settings_lock()])


@pytest.mark.parametrize("lease", ["lease_b", "lease_missing"])
def test_a_lease_that_is_not_the_openers_runners_rolls_the_unit_back(host: _Host, lease: str) -> None:
    before = host.rows()
    with pytest.raises(TransactionMisuse), host.units_of(host.a).begin() as unit:
        unit.lock_set(keys=[runner_lock("rn_a")], leases=[lease])
    assert host.rows() == before
    assert before["store_locks"] == []


def test_an_offline_unit_covers_everything_and_locks_nothing(host: _Host) -> None:
    files = runner_store_files(SystemClock()).reads_for("rn_a")
    with files.open(host.url, "rn_a") as offline:
        repository = _Participant(offline.connections)
        offline_engine = offline.connections._engine  # pyright: ignore[reportPrivateUsage]  # no public accessor
        with offline.units.begin() as unit:
            assert unit.locked
            with _refused(offline_engine, GraduationError):
                unit.lock_set(keys=[host_settings_lock()])
            repository.record_under_key("offline", key=host_settings_lock(), transaction=unit)
            repository.record_under_lease(1, lease="lease_a1", transaction=unit)
            with pytest.raises(TransactionMisuse):
                tx.connection_for(host.a, unit)
        with offline.units.read() as read:
            assert repository.entries(transaction=read) == ["offline"]
            with pytest.raises(TransactionMisuse):
                repository.record_entry("x", transaction=cast(RunnerTransaction, read))
    rows = host.rows()
    assert rows["store_locks"] == []
    assert len(rows["outbound_buffer"]) == 1


@pytest.mark.parametrize("write", [False, True])
def test_an_operation_that_cannot_open_its_connection_names_itself(tmp_path: Path, write: bool) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path}")
    store = RunnerStoreConnections(engine, runner_store_errors())
    with (
        pytest.raises(RunnerStoreError, match="runner store record_entry failed"),
        tx.connection_in(store, None, "record_entry", write=write),
    ):
        pass
    engine.dispose()


def test_a_failing_read_without_a_unit_names_itself(host: _Host) -> None:
    with (
        pytest.raises(RunnerStoreError, match="runner store entries failed"),
        tx.connection_in(host.unbound, None, "entries") as conn,
    ):
        conn.execute(sa.text("SELECT * FROM no_such_table"))


def test_a_read_unit_is_refused_for_a_write(host: _Host) -> None:
    before = host.rows()
    with host.units.read() as read:
        with _refused(host.engine):
            _Participant(host.a).record_entry("x", transaction=cast(RunnerTransaction, read))
        with _refused(host.engine):
            tx.connection_for(host.a, cast(RunnerTransaction, read))
    with _refused(host.engine):
        _Participant(host.a).entries(transaction=read)
    assert host.rows() == before


def test_a_write_unit_serves_a_read_of_its_own_writes(host: _Host) -> None:
    repository = _Participant(host.a)
    with host.units.begin() as unit:
        repository.record_entry("seen", transaction=unit)
        assert repository.entries(transaction=unit) == ["seen"]
    with host.units.begin() as unit:
        assert repository.entries(transaction=unit.lock_set()) == ["seen"]


def test_a_read_unit_holds_one_snapshot_across_a_commit(host: _Host) -> None:
    repository = _Participant(host.a)
    repository.record_entry("first")
    with host.units.read() as read:
        assert repository.entries(transaction=read) == ["first"]
        writer = threading.Thread(target=repository.record_entry, args=("second",))
        writer.start()
        writer.join(timeout=30)
        assert not writer.is_alive()
        assert repository.entries(transaction=read) == ["first"]
    assert repository.entries() == ["first", "second"]


_AdmissionWrite = Callable[[_Host, LockedRunnerTransaction], None]


def _record_attachment(host: _Host, transaction: LockedRunnerTransaction) -> None:
    AttachmentStore(host.a).record_attachment(
        lease_id="lease_a1",
        chunk_id="ch",
        node_id="nd",
        epoch=1,
        name="n",
        content="x",
        attached_at=_NOW,
        transaction=transaction,
    )


def _record_git_commit_declaration(host: _Host, transaction: LockedRunnerTransaction) -> None:
    GitCommitDeclarationStore(host.a).record_git_commit_declaration(
        lease_id="lease_a1",
        chunk_id="ch",
        node_id="nd",
        epoch=1,
        environment_id="e1",
        repo="widget",
        branch="feat/x",
        commit="c1",
        declared_at=_NOW,
        transaction=transaction,
    )


_ADMISSION_WRITES: list[_AdmissionWrite] = [_record_attachment, _record_git_commit_declaration]


def _admitted(host: _Host) -> tuple[dict[str, str], int]:
    declarations = GitCommitDeclarationStore(host.a).git_commit_declarations_for_lease("lease_a1")
    return AttachmentStore(host.a).attachments_for_lease("lease_a1"), len(declarations)


@pytest.mark.parametrize("write", _ADMISSION_WRITES)
def test_an_admission_write_is_refused_a_unit_that_does_not_lock_its_lease(host: _Host, write: _AdmissionWrite) -> None:
    with host.units_of(host.a).begin() as unit:
        other = unit.lock_set(leases=["lease_a2"])
        with _refused(host.engine):
            write(host, other)
    with host.units_of(host.a).begin() as unit, _refused(host.engine):
        write(host, cast(LockedRunnerTransaction, unit))
    assert _admitted(host) == ({}, 0)


@pytest.mark.parametrize("write", _ADMISSION_WRITES)
def test_an_admission_write_is_refused_an_exited_or_another_databases_unit(
    host: _Host, tmp_path: Path, write: _AdmissionWrite
) -> None:
    with host.units_of(host.a).begin() as unit:
        exited = unit.lock_set(leases=["lease_a1"])
    with _refused(host.engine):
        write(host, exited)
    elsewhere = _host(tmp_path / "elsewhere.db")
    with elsewhere.units_of(elsewhere.a).begin() as unit:
        foreign = unit.lock_set(leases=["lease_a1"])
        with _refused(host.engine):
            write(host, foreign)
    elsewhere.engine.dispose()
    assert _admitted(host) == ({}, 0)


@pytest.mark.parametrize("write", _ADMISSION_WRITES)
def test_an_admission_write_commits_with_the_unit_that_locks_its_lease(host: _Host, write: _AdmissionWrite) -> None:
    with host.units_of(host.a).begin() as unit:
        write(host, unit.lock_set(leases=["lease_a1"]))
    attachments, declarations = _admitted(host)
    assert len(attachments) + declarations == 1


def test_the_shell_mint_writes_refuse_a_unit_that_does_not_lock_the_lease() -> None:
    ctx, lease = mint(FakeHub())
    [fact] = [e for e in ctx.stores.outbound.pending_outbound() if e.kind == LEASE_MINTED]
    now = ctx.clock.now()
    with pytest.raises(TransactionMisuse), lease_locked(ctx.stores.transactions, "lease_other") as unit:
        ctx.stores.outbound.ack_shell_mint(fact.seq, lease.lease_id, acked_at=now, transaction=unit)
    with pytest.raises(TransactionMisuse), lease_locked(ctx.stores.transactions, "lease_other") as unit:
        ctx.stores.lease_record.record_shell_disposition(
            lease.lease_id, disposition="admitted", at=now, transaction=unit
        )
    with pytest.raises(TransactionMisuse), lease_locked(ctx.stores.transactions, "lease_other") as unit:
        ctx.stores.lease_record.record_shell_submitted(lease.lease_id, at=now, transaction=unit)
