"""Observe which leases each runner unit of work locks."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
import sqlalchemy as sa

from winter_fleet.runner.store.internal import transactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections


def locked_leases(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The leases each later unit locks, in the order the units graduate."""
    locked: list[list[str]] = []
    lock = transactions.lock_leases

    def recording(conn: sa.Connection, store: RunnerStoreConnections, lease_ids: Sequence[str]) -> None:
        locked.append(list(lease_ids))
        lock(conn, store, lease_ids)

    monkeypatch.setattr(transactions, "lock_leases", recording)
    return locked
