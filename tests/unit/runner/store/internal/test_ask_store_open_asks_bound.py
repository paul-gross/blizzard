"""``AskStore.open_asks`` reads park rows only for the live asks it classifies (unit tier)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Connection, Executable, Row, Select

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    create_all,
    create_engine_from_url,
    runner_metadata,
    runner_store_errors,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.store.internal.ask_store import AskStore
from winter_fleet.runner.store.internal.lease_record_store import LeaseRecordStore
from winter_fleet.runner.store.schema import lease_closures
from winter_fleet.runner.store.scoped import RunnerStoreConnections

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_HISTORY = 25


class _RowCountingConnections(RunnerStoreConnections):
    """Real connections that count the rows every ``all`` read, and every read-transaction statement, returns."""

    rows_read = 0

    def all(self, stmt: Select[Any]) -> list[Row[Any]]:
        rows = super().all(stmt)
        self.rows_read += len(rows)
        return rows

    @contextmanager
    def read_transaction(self) -> Generator[Connection]:
        with super().read_transaction() as conn:
            yield cast(Connection, _RowCountingConnection(conn, self))


class _RowCountingConnection:
    """A read transaction's connection whose every ``execute`` adds the rows it returns to the tally."""

    def __init__(self, conn: Connection, tally: _RowCountingConnections) -> None:
        self._conn = conn
        self._tally = tally

    def execute(self, stmt: Executable) -> list[Row[Any]]:
        rows = list(self._conn.execute(stmt))
        self._tally.rows_read += len(rows)
        return rows


def test_open_asks_does_not_read_the_park_rows_of_closed_leases(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    create_all(runner_metadata, engine)
    counting = _RowCountingConnections(engine, runner_store_errors(), FIXTURE_RUNNER_ID)
    asks = AskStore(counting)
    leases = LeaseRecordStore(counting)

    def mint(lease_id: str, chunk_id: str) -> None:
        leases.record_mint(
            new_mint(
                NewLease(
                    lease_id=lease_id,
                    chunk_id=chunk_id,
                    graph_id="gr_1",
                    node_id="nd",
                    node_name="build",
                    epoch=1,
                    retries_max=2,
                    created_at=_NOW,
                )
            )
        )

    for i in range(_HISTORY):
        lease, question = f"lease_old_{i}", f"q_old_{i}"
        mint(lease, "ch_old")
        record_ask_in_unit(
            asks,
            lease_id=lease,
            chunk_id="ch_old",
            question_id=question,
            question="?",
            options=[],
            asked_at=_NOW,
        )
        asks.record_park(lease_id=lease, chunk_id="ch_old", question_id=question, parked_at=_NOW)
        asks.record_park_resume(lease_id=lease, question_id=question, resumed_at=_NOW)
        with counting.begin() as conn:
            conn.execute(
                lease_closures.insert().values(
                    runner_id=FIXTURE_RUNNER_ID,
                    lease_id=lease,
                    chunk_id="ch_old",
                    node_id="nd",
                    reason="transitioned",
                    closed_at=_NOW,
                )
            )
    mint("lease_live", "ch_live")
    record_ask_in_unit(
        asks,
        lease_id="lease_live",
        chunk_id="ch_live",
        question_id="q_live",
        question="?",
        options=[],
        asked_at=_NOW,
    )
    asks.record_park(lease_id="lease_live", chunk_id="ch_live", question_id="q_live", parked_at=_NOW)
    counting.rows_read = 0

    open_asks = asks.open_asks()

    assert [a.question_id for a in open_asks] == ["q_live"]
    # one live ask + its one park fact; the closed history contributes nothing
    assert counting.rows_read == 2


def test_ask_parked_lease_ids_does_not_read_the_never_resumed_parks_of_closed_leases(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    create_all(runner_metadata, engine)
    counting = _RowCountingConnections(engine, runner_store_errors(), FIXTURE_RUNNER_ID)
    asks = AskStore(counting)
    for i in range(_HISTORY):
        lease, question = f"lease_old_{i}", f"q_old_{i}"
        asks.record_park(lease_id=lease, chunk_id="ch_old", question_id=question, parked_at=_NOW)
        with counting.begin() as conn:
            conn.execute(
                lease_closures.insert().values(
                    runner_id=FIXTURE_RUNNER_ID,
                    lease_id=lease,
                    chunk_id="ch_old",
                    node_id="nd",
                    reason="terminal",
                    closed_at=_NOW,
                )
            )
    asks.record_park(lease_id="lease_live", chunk_id="ch_live", question_id="q_live", parked_at=_NOW)
    counting.rows_read = 0

    assert asks.ask_parked_lease_ids() == {"lease_live"}
    assert counting.rows_read == 1
