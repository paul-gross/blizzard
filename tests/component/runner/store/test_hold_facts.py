"""``hold_facts``: each :class:`ChunkHoldFacts` field reflects its seeded rows, read on the unit's own transaction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import (
    connection_for_runner,
    record_ask_in_unit,
    record_binding_recovery_in_unit,
    record_requeue_in_unit,
    record_takeover_in_unit,
)
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.runner.environments.recovery import BindingRecovery, BindingRelease
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.closure import SHELL_QUARANTINED
from winter_fleet.runner.leases.model import NewLease

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)
_LATER = _NOW + timedelta(minutes=1)

_NOTHING = ChunkHoldFacts(
    takeover_open=False,
    recovery_pending=False,
    active_lease=None,
    requeue_pending=False,
    escalation_lease_ids=frozenset(),
    binding_held=False,
    ask_unparked=False,
    shell_quarantined=False,
)


def _store(tmp_path: Path, name: str = "runner.db") -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / name}")


def _facts(store: SqlAlchemyRunnerStore) -> ChunkHoldFacts:
    with connection_for_runner(store) as unit:
        return store.hold_facts("ch_1", transaction=unit)


def _mint(store: SqlAlchemyRunnerStore, lease_id: str = "lease_1", chunk_id: str = "ch_1") -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=chunk_id,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )


def _close(store: SqlAlchemyRunnerStore, reason: str) -> None:
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason=reason, closed_at=_NOW)


def test_a_chunk_nothing_holds_reports_nothing(tmp_path: Path) -> None:
    assert _facts(_store(tmp_path)) == _NOTHING


def test_another_chunks_hold_is_not_reported(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _mint(store, "lease_2", "ch_2")
    store.record_binding(chunk_id="ch_2", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    record_ask_in_unit(
        store, lease_id="lease_2", chunk_id="ch_2", question_id="q", question="?", options=[], asked_at=_NOW
    )
    record_requeue_in_unit(store, chunk_id="ch_2", at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_2",
        chunk_id="ch_2",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )
    record_binding_recovery_in_unit(
        store, BindingRecovery("ch_2", "lease_2", "route", 2, "ws", ("e1",), (1,)), recorded_at=_NOW
    )
    with connection_for_runner(store) as unit:
        store.record_binding_release(
            BindingRelease("ch_2", "route", 2, "ws", ("e1",), (1,), "throttled"), recorded_at=_NOW, transaction=unit
        )
    _mint(store, "lease_3", "ch_3")
    store.record_closure(lease_id="lease_3", chunk_id="ch_3", node_id="nd_build", reason="escalated", closed_at=_NOW)
    _mint(store, "lease_4", "ch_4")
    store.record_closure(
        lease_id="lease_4", chunk_id="ch_4", node_id="nd_build", reason=SHELL_QUARANTINED, closed_at=_NOW
    )

    assert _facts(store) == _NOTHING


def test_the_live_lease_its_binding_and_its_unparked_ask_are_reported(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _mint(store)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)

    held = _facts(store)
    assert held.binding_held
    assert held.active_lease == store.active_lease("lease_1")
    assert not held.ask_unparked

    record_ask_in_unit(
        store, lease_id="lease_1", chunk_id="ch_1", question_id="q", question="?", options=[], asked_at=_NOW
    )
    assert _facts(store).ask_unparked
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="q", parked_at=_NOW)
    assert not _facts(store).ask_unparked

    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_LATER)
    assert not _facts(store).binding_held


def test_a_live_escalation_is_reported_until_it_is_resolved(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _mint(store)
    _close(store, "escalated")

    escalated = _facts(store)
    assert escalated.escalation_lease_ids == frozenset({"lease_1"})
    assert escalated.active_lease is None

    store.record_escalation_closure(chunk_id="ch_1", reason="superseded", at=_LATER)
    assert _facts(store).escalation_lease_ids == frozenset()


def test_a_shell_quarantine_is_reported_apart_from_a_pending_recovery(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _mint(store)
    _close(store, SHELL_QUARANTINED)

    quarantined = _facts(store)
    assert quarantined.shell_quarantined
    assert not quarantined.recovery_pending


def test_an_unconsumed_requeue_and_an_open_takeover_are_reported(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _mint(store)
    record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )

    facts = _facts(store)
    assert facts.requeue_pending
    assert facts.takeover_open

    store.record_takeover_end(takeover_id="tko_1", ended_at=_LATER)
    assert not _facts(store).takeover_open


def test_a_recovery_is_pending_until_its_completion(tmp_path: Path) -> None:
    store = _store(tmp_path)
    record_binding_recovery_in_unit(
        store, BindingRecovery("ch_1", "lease_1", "route", 2, "ws", ("e1",), (1,)), recorded_at=_NOW
    )
    assert _facts(store).recovery_pending

    store.complete_binding_recovery(chunk_id="ch_1", lease_id="lease_1", route_id="route", completed_at=_LATER)
    assert not _facts(store).recovery_pending


def test_a_release_intent_is_pending_until_its_completion(tmp_path: Path) -> None:
    store = _store(tmp_path)
    release = BindingRelease("ch_1", "route", 2, "ws", ("e1",), (1,), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(release, recorded_at=_NOW, transaction=unit)
    assert _facts(store).recovery_pending

    store.complete_binding_release(chunk_id="ch_1", route_id="route", epoch=2, completed_at=_LATER)
    assert not _facts(store).recovery_pending


def test_the_read_runs_on_the_units_own_transaction(tmp_path: Path) -> None:
    store = _store(tmp_path)
    release = BindingRelease("ch_1", "route", 2, "ws", ("e1",), (1,), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(release, recorded_at=_NOW, transaction=unit)
        assert store.hold_facts("ch_1", transaction=unit).recovery_pending  # uncommitted, seen on the same connection


def test_a_foreign_or_ended_unit_is_refused(tmp_path: Path) -> None:
    store, other = _store(tmp_path), _store(tmp_path, "other.db")
    with connection_for_runner(other) as foreign, pytest.raises(TransactionMisuse):
        store.hold_facts("ch_1", transaction=foreign)
    with connection_for_runner(store) as ended:
        pass
    with pytest.raises(TransactionMisuse):
        store.hold_facts("ch_1", transaction=ended)
