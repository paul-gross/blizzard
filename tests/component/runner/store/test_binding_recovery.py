"""Recovery journal survives reopening and remains isolated between runners."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from tests.support.declaration_seeds import lease_locked
from tests.support.runner_fakes import make_store
from tests.support.runner_mint import new_mint
from tests.support.runner_units import locked_unit
from tests.support.takeover_unit import connection_for_runner, record_binding_recovery_in_unit
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.runner.environments.recovery import BindingRecovery, BindingRelease
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.internal.binding_recovery_store import BindingRecoveryStore
from winter_fleet.runner.store.internal.environment_store import EnvironmentStore
from winter_fleet.runner.store.schema import metadata
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, runner_lock

_NOW = datetime(2026, 12, 6, tzinfo=UTC)


def test_replay_and_scoped_completion(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    metadata.create_all(engine)
    a = BindingRecoveryStore(RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("test")), "a"))
    b = BindingRecoveryStore(RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("test")), "b"))
    intent = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e1", "e2"), (11, 12))
    record_binding_recovery_in_unit(a, intent, recorded_at=_NOW)
    record_binding_recovery_in_unit(b, intent, recorded_at=_NOW)
    reopened = BindingRecoveryStore(RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("test")), "a"))
    assert reopened.pending_binding_recoveries() == [intent]
    reopened.complete_binding_recovery(chunk_id="chunk", lease_id="lease", route_id="other", completed_at=_NOW)
    assert reopened.pending_binding_recoveries() == [intent]
    reopened.complete_binding_recovery(chunk_id="chunk", lease_id="lease", route_id="route", completed_at=_NOW)
    reopened.complete_binding_recovery(chunk_id="chunk", lease_id="lease", route_id="route", completed_at=_NOW)
    assert reopened.pending_binding_recoveries() == []
    assert b.pending_binding_recoveries() == [intent]
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM binding_recoveries")).scalar_one() == 2
        assert conn.execute(sa.text("SELECT count(*) FROM binding_recovery_completions")).scalar_one() == 1
    engine.dispose()


def test_failed_insert_preserves_existing_intent(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    metadata.create_all(engine)
    store = BindingRecoveryStore(RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("test")), "a"))
    intent = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e1",), (11,))
    record_binding_recovery_in_unit(store, intent, recorded_at=_NOW)
    with pytest.raises(IntegrityError):
        record_binding_recovery_in_unit(
            store, BindingRecovery("chunk", "lease", "other", 4, "ws", (), ()), recorded_at=_NOW
        )
    assert store.pending_binding_recoveries() == [intent]
    engine.dispose()


def test_held_binding_ids_are_ordered_and_distinguish_a_rebind(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="chunk", environment_id="z", workdir="/z", bound_at=_NOW)
    store.record_binding(chunk_id="chunk", environment_id="a", workdir="/a", bound_at=_NOW)
    first = store.held_binding_ids("chunk")
    paired = store.identified_held_bindings("chunk")
    assert [(item.binding_id, item.binding.environment_id) for item in paired] == [(first[0], "z"), (first[1], "a")]
    assert len(first) == 2 and first == tuple(sorted(first))
    store.record_release(chunk_id="chunk", environment_id="z", released_at=_NOW + timedelta(seconds=1))
    store.record_binding(chunk_id="chunk", environment_id="z", workdir="/z", bound_at=_NOW + timedelta(seconds=2))
    rebound = store.held_binding_ids("chunk")
    assert len(rebound) == 2 and rebound == tuple(sorted(rebound))
    assert len(set(first) & set(rebound)) == 1
    assert [(item.binding_id, item.binding.environment_id) for item in store.identified_held_bindings("chunk")] == [
        (rebound[0], "a"),
        (rebound[1], "z"),
    ]
    assert [(item.binding_id, item.binding.environment_id) for item in paired] == [(first[0], "z"), (first[1], "a")]


def test_intent_joins_takeover_transaction_and_rolls_back(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    intent = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e1",), ())
    with pytest.raises(RuntimeError, match="rollback"), connection_for_runner(store) as unit:
        assert store.identified_held_bindings("chunk", transaction=unit) == ()
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=unit)
        raise RuntimeError("rollback")
    assert store.pending_binding_recoveries() == []
    with connection_for_runner(store) as unit:
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=unit)
    assert store.pending_binding_recoveries() == [intent]


def test_intent_rejects_a_foreign_unit_a_lease_locked_and_a_wrong_runner_locked_transaction(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease",
                chunk_id="chunk",
                graph_id="gr",
                node_id="nd",
                node_name="build",
                epoch=3,
                retries_max=1,
                created_at=_NOW,
            )
        )
    )
    intent = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e1",), ())
    with pytest.raises(TransactionMisuse):
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=cast(LockedRunnerTransaction, object()))
    with lease_locked(store, "lease") as transaction, pytest.raises(TransactionMisuse):
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=transaction)
    with locked_unit(store, runner_lock("another-runner")) as transaction, pytest.raises(TransactionMisuse):
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=transaction)
    with locked_unit(store, runner_lock("another-runner")) as transaction, pytest.raises(TransactionMisuse):
        store.record_binding_release(
            BindingRelease("chunk", "route", 3, "ws", ("e1",), (), "throttled"),
            recorded_at=_NOW,
            transaction=transaction,
        )
    assert store.pending_binding_recoveries() == []


def test_identified_bindings_are_runner_scoped(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="a")
    other = EnvironmentStore(RunnerStoreConnections(store.engine, RunnerStoreErrorFactory(get_logger("test")), "b"))
    store.record_binding(chunk_id="chunk", environment_id="a", workdir="/a", bound_at=_NOW)
    other.record_binding(chunk_id="chunk", environment_id="b", workdir="/b", bound_at=_NOW)
    assert [row.binding.environment_id for row in store.identified_held_bindings("chunk")] == ["a"]
    assert [row.binding.environment_id for row in other.identified_held_bindings("chunk")] == ["b"]


def test_lease_less_release_is_durable_and_runner_scoped(tmp_path: Path) -> None:
    path = tmp_path / "runner.db"
    a = make_store(f"sqlite:///{path}", runner_id="a")
    b = make_store(f"sqlite:///{path}", runner_id="b")
    intent = BindingRelease("chunk", "route", 3, "ws", ("one",), (11,), "throttled")
    with connection_for_runner(a) as unit:
        a.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    assert a.pending_binding_releases() == [intent]
    assert b.pending_binding_releases() == []
    reopened = make_store(f"sqlite:///{path}", runner_id="a")
    assert reopened.pending_binding_releases() == [intent]
    reopened.complete_binding_release(chunk_id="chunk", route_id="other", epoch=3, completed_at=_NOW)
    assert reopened.pending_binding_releases() == [intent]
    reopened.complete_binding_release(chunk_id="chunk", route_id="route", epoch=3, completed_at=_NOW)
    reopened.complete_binding_release(chunk_id="chunk", route_id="route", epoch=3, completed_at=_NOW)
    assert reopened.pending_binding_releases() == []


def test_same_route_and_lease_can_start_fresh_after_refused_attempt(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    first = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e",), (1,), "first")
    second = BindingRecovery("chunk", "lease", "route", 3, "ws", ("e",), (1,), "second")
    with connection_for_runner(store) as unit:
        store.record_binding_recovery(first, recorded_at=_NOW, transaction=unit)
    store.complete_binding_recovery(
        chunk_id="chunk", lease_id="lease", route_id="route", attempt_id="first", completed_at=_NOW
    )
    with connection_for_runner(store) as unit:
        store.record_binding_recovery(second, recorded_at=_NOW, transaction=unit)
    assert store.pending_binding_recoveries() == [second]

    throttled = BindingRelease("other", "route", 3, "ws", ("e",), (1,), "throttled", "first")
    incomplete = BindingRelease("other", "route", 3, "ws", ("e",), (1,), "incomplete-binding", "second")
    with connection_for_runner(store) as unit:
        assert store.record_binding_release(throttled, recorded_at=_NOW, transaction=unit)
    store.complete_binding_release(chunk_id="other", route_id="route", epoch=3, attempt_id="first", completed_at=_NOW)
    with connection_for_runner(store) as unit:
        assert store.record_binding_release(incomplete, recorded_at=_NOW, transaction=unit)
    assert store.pending_binding_releases() == [incomplete]


def test_release_completion_joins_identity_transaction(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    intent = BindingRelease("chunk", "route", 3, "ws", ("e",), (1,), "throttled", "attempt")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    with pytest.raises(RuntimeError, match="rollback"), connection_for_runner(store) as unit:
        store.complete_binding_release(
            chunk_id="chunk", route_id="route", epoch=3, attempt_id="attempt", completed_at=_NOW, transaction=unit
        )
        raise RuntimeError("rollback")
    assert store.pending_binding_releases() == [intent]
    with connection_for_runner(store) as unit:
        store.complete_binding_release(
            chunk_id="chunk", route_id="route", epoch=3, attempt_id="attempt", completed_at=_NOW, transaction=unit
        )
    assert store.pending_binding_releases() == []
