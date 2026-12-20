"""Settings writes are scoped, revision-conditioned and atomic."""

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from tests.support.runner_fakes import make_store, runner_store_errors
from tests.support.runner_units import runner_settings_unit
from tests.support.scaffolding import count_queries, count_rows_read
from tests.support.straddle import read_straddling
from winter_fleet.foundation.clock import FixedClock, IClock
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid, SettingsRevisionConflict
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry, FieldChange
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.store.scoped import RunnerStoreConnections


def _valid(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {}


def _bad_agents(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {"agents": "bad"}


def _write(settings: RunnerSettingsStore, change: Change, **kwargs: Any) -> tuple[FieldChange, ...]:
    with runner_settings_unit(settings) as transaction:
        return settings.write(change, **kwargs, transaction=transaction)


def _seed(settings: RunnerSettingsStore, file: ConfigView, keys: Sequence[str], **kwargs: Any) -> None:
    with runner_settings_unit(settings) as transaction:
        settings.seed(file, keys, **kwargs, transaction=transaction)


def test_writes_validate_and_keep_revision_and_identity_atomic(tmp_path: Path) -> None:
    base = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    now = datetime(2026, 11, 1, tzinfo=UTC)
    identity = RunnerIdentityStore(base.connections)
    identity.record_runner_identity(RunnerIdentity(base.connections.bound_runner_id(), "one", now))
    settings = RunnerSettingsStore(base.connections, FixedClock(now))

    _write(settings, Change("edit", sets={"agents": 2}), if_match=0, validate=_valid, door="cli", actor="test")
    assert settings.snapshot().entries == {"agents": Entry(2)}
    with pytest.raises(SettingsRevisionConflict):
        _write(settings, Change("edit", sets={"agents": 3}), if_match=0, validate=_valid, door="cli", actor="test")
    with pytest.raises(SettingsInvalid):
        _write(
            settings,
            Change("edit", sets={"agents": 3}),
            if_match=1,
            validate=_bad_agents,
            door="cli",
            actor="test",
        )
    assert settings.snapshot().revision == 1
    assert not _write(
        settings, Change("edit", sets={"agents": 2}), if_match=1, validate=_valid, door="cli", actor="test"
    )
    assert settings.snapshot().revision == 1
    _write(
        settings, Change("edit", unsets=frozenset({"agents"})), if_match=1, validate=_valid, door="cli", actor="test"
    )
    assert settings.snapshot().entries == {"agents": Entry(None, at_default=True)}
    sibling = RunnerSettingsStore(
        RunnerStoreConnections(base.engine, runner_store_errors(), "sibling"), FixedClock(now)
    )
    assert sibling.snapshot().revision == 0
    assert not sibling.snapshot().entries


def test_history_and_provenance_are_bounded(tmp_path: Path) -> None:
    base = make_store(f"sqlite:///{tmp_path / 'history.db'}")
    now = datetime(2026, 11, 1, tzinfo=UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", now)
    )
    settings = RunnerSettingsStore(base.connections, FixedClock(now))

    def grow(start: int, end: int) -> None:
        for revision in range(start, end):
            _write(
                settings,
                Change("edit", sets={"agents": revision}),
                if_match=revision,
                validate=_valid,
                door="cli",
                actor="test",
            )

    grow(0, 5)
    reads = (
        count_queries(base.engine, lambda: settings.changes(limit=3)),
        count_rows_read(base.engine, lambda: settings.changes(limit=3)),
        count_rows_read(base.engine, settings.provenance),
    )
    grow(5, 25)
    assert (
        reads
        == (
            count_queries(base.engine, lambda: settings.changes(limit=3)),
            count_rows_read(base.engine, lambda: settings.changes(limit=3)),
            count_rows_read(base.engine, settings.provenance),
        )
        == (2, 3, 1)  # SQLite BEGIN plus SELECT.
    )
    page = settings.changes(limit=3)
    assert [c.revision for c in page] == [25, 24, 23]
    assert [c.revision for c in settings.changes(limit=3, before=page[-1].id)] == [22, 21, 20]
    assert settings.provenance()["agents"].revision == 25
    assert settings.provenance()["agents"].diff[0].new == Entry(24)
    sibling = RunnerSettingsStore(
        RunnerStoreConnections(base.engine, runner_store_errors(), "sibling"), FixedClock(now)
    )
    assert sibling.changes(limit=3) == ()
    assert sibling.provenance() == {}


def test_competing_writers_and_coherent_snapshot(tmp_path: Path) -> None:
    base = make_store(f"sqlite:///{tmp_path / 'concurrent.db'}")
    now = datetime(2026, 11, 1, tzinfo=UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", now)
    )
    settings = RunnerSettingsStore(base.connections, FixedClock(now))
    barrier = Barrier(2)

    def writer(value: int) -> bool:
        barrier.wait(timeout=5)
        try:
            _write(
                settings, Change("edit", sets={"agents": value}), if_match=0, validate=_valid, door="cli", actor="test"
            )
        except SettingsRevisionConflict:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(writer, (1, 2))) == [False, True]
    old = settings.snapshot()
    straddled = read_straddling(
        base.engine,
        settings.snapshot,
        after="FROM runner_settings",
        write=lambda: _write(
            settings, Change("edit", sets={"agents": 9}), if_match=1, validate=_valid, door="cli", actor="test"
        ),
    )
    assert straddled == old
    assert settings.snapshot().revision == 2
    assert settings.snapshot().entries == {"agents": Entry(9)}


def _identified(tmp_path: Path, clock: IClock) -> tuple[RunnerSettingsStore, RunnerSettingsStore]:
    base = make_store(f"sqlite:///{tmp_path / 'rollback.db'}")
    now = datetime(2026, 11, 1, tzinfo=UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", now)
    )
    return RunnerSettingsStore(base.connections, clock), RunnerSettingsStore(base.connections, FixedClock(now))


def test_a_failed_audit_insert_rolls_back_revision_and_entries(tmp_path: Path) -> None:
    class AuditFails:
        def __init__(self) -> None:
            self.calls = 0

        def now(self) -> datetime:
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("audit failed")
            return datetime(2026, 11, 1, tzinfo=UTC)

    failing, healthy = _identified(tmp_path, AuditFails())
    with pytest.raises(RuntimeError, match="audit failed"):
        _write(failing, Change("edit", sets={"agents": 2}), if_match=0, validate=_valid, door="cli", actor="test")
    assert healthy.snapshot().revision == 0
    assert not healthy.snapshot().entries
    assert healthy.changes(limit=3) == ()


def test_a_moving_write_records_its_provenance(tmp_path: Path) -> None:
    _, settings = _identified(tmp_path, FixedClock(datetime(2026, 11, 1, tzinfo=UTC)))
    _write(
        settings,
        Change("edit", sets={"agents": 2}),
        if_match=0,
        validate=_valid,
        door="api",
        actor="me",
        apply_id="apply_1",
    )
    (change,) = settings.changes(limit=3)
    assert (change.door, change.actor, change.apply_id, change.revision) == ("api", "me", "apply_1", 1)


def test_two_concurrent_seeds_yield_one_revision_per_key(tmp_path: Path) -> None:
    _, settings = _identified(tmp_path, FixedClock(datetime(2026, 11, 1, tzinfo=UTC)))
    file = ConfigView.unchecked({"agents": 3, "worker": {"path": ["a"]}})
    barrier = Barrier(2)

    def seed(_: int) -> None:
        barrier.wait(timeout=5)
        _seed(settings, file, ["agents", "worker.path"], validate=_valid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(seed, (1, 2)))
    assert settings.snapshot().entries == {"agents": Entry(3), "worker.path": Entry(["a"])}
    assert settings.snapshot().revision == 2
    assert [c.revision for c in settings.changes(limit=5)] == [2, 1]
