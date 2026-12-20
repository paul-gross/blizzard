"""A worker's ask decides under its lease's lock."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.lease_lock_spy import locked_leases
from tests.support.runner_fakes import make_store
from tests.support.runner_mint import new_mint
from tests.support.runner_units import bound_runner_id
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.leases.asks import AskService
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.leases.worker_lease import WorkerLease

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)


def test_the_ask_unit_locks_its_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_mint(new_mint(NewLease("lease_1", "ch_1", "gr_1", "nd_build", "build", 1, 2, _NOW)))
    lease = store.active_lease("lease_1")
    assert lease is not None
    service = AskService(store, store, store, bound_runner_id(store), FixedClock(_NOW))
    locked = locked_leases(monkeypatch)
    service.record_ask(WorkerLease(lease=lease, active=True), question="which way?", options=[])
    assert locked == [["lease_1"]]
