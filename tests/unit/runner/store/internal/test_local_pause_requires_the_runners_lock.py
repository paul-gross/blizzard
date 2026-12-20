"""The local pause write runs only on a unit that locks its own runner's key (unit tier)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    create_all,
    create_engine_from_url,
    runner_metadata,
    runner_store_errors,
)
from tests.support.runner_units import locked_unit
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.runner.store.internal.pause_store import PauseStore
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import runner_lock

_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)


def test_record_local_pause_refuses_a_unit_that_locked_another_runner(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    create_all(runner_metadata, engine)
    connections = RunnerStoreConnections(engine, runner_store_errors(), FIXTURE_RUNNER_ID)
    pause = PauseStore(connections)

    with locked_unit(pause, runner_lock("rn_another")) as transaction, pytest.raises(TransactionMisuse):
        pause.record_local_pause(
            paused=True,
            at=_NOW,
            by="operator",
            report_kind="runner.locally_paused",
            report_payload="{}",
            transaction=transaction,
        )

    with connections.reading("test") as conn:
        for table in ("local_pause_facts", "outbound_buffer"):
            assert conn.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
    engine.dispose()
