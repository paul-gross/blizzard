"""The lease mint and the takeover open each record their own facts only: the lease's capability token is the token
store's, composed beside them by the caller in the same unit (unit tier)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    create_all,
    create_engine_from_url,
    runner_metadata,
    runner_store_errors,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import connection_for_runner
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.store.internal.lease_record_store import LeaseRecordStore
from winter_fleet.runner.store.internal.takeover_store import TakeoverStore
from winter_fleet.runner.store.scoped import RunnerStoreConnections

_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)


def _token_rows(connections: RunnerStoreConnections) -> int:
    with connections.reading("test") as conn:
        return int(conn.execute(sa.text("SELECT count(*) FROM lease_tokens")).scalar_one())


def test_the_lease_mint_and_the_takeover_open_write_no_lease_token_row(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    create_all(runner_metadata, engine)
    connections = RunnerStoreConnections(engine, runner_store_errors(), FIXTURE_RUNNER_ID)
    leases, takeovers = LeaseRecordStore(connections), TakeoverStore(connections)

    leases.record_mint(new_mint(NewLease("lease_1", "ch_1", "gr_1", "nd_build", "build", 1, 2, _NOW)))
    with connection_for_runner(leases) as transaction:
        leases.record_mint(
            new_mint(NewLease("lease_2", "ch_1", "gr_1", "nd_build", "build", 2, 2, _NOW)), transaction=transaction
        )
    with connection_for_runner(takeovers) as transaction:
        takeovers.record_takeover(
            transaction=transaction,
            takeover_id="tko_1",
            chunk_id="ch_1",
            lease_id="lease_2",
            workdir="/ws/e1",
            fence_epoch=3,
            hold_epoch=2,
            opened_at=_NOW,
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
            fence_payload='{"chunk_id": "ch_1", "epoch": 3}',
        )

    assert _token_rows(connections) == 0
    engine.dispose()
