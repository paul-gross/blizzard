"""The host half of a runner transfer reads the destination once per source batch for each carried table, never once
per source row; an appended row a batch repeats collapses onto the one destination row it was appended as."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

from tests.support.runner_fakes import make_store, runner_store_errors
from tests.support.scaffolding import capture_statements
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.store import schema, wiring
from winter_fleet.runner.store.internal.host_ingest_store import HostIngestStore
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transfer.rows import RowCopy

_AT = datetime(2026, 11, 19, tzinfo=UTC)
_RUNNER = "rn_01JX00000000000000000000BB"


def _engine(tmp_path: Path, name: str) -> sa.Engine:
    return make_store(f"sqlite:///{tmp_path / name}").engine


def _seed_host_rows(engine: sa.Engine, size: int) -> None:
    with engine.begin() as conn:
        for n in range(size):
            at = _AT + timedelta(minutes=n)
            conn.execute(schema.external_usage_samples.insert().values(slug=f"s{n}", sampled_at=at, payload="{}"))
            conn.execute(
                schema.graph_artifacts.insert().values(
                    graph_id=f"g{n}", name="plan", ordinal=0, kind="md", content="x", recorded_at=at
                )
            )


def _merge(source: sa.Engine, destination: sa.Engine) -> RowCopy:
    src = RunnerStoreConnections(source, runner_store_errors(), _RUNNER)
    dst = RunnerStoreConnections(destination, runner_store_errors(), _RUNNER)
    read_units = wiring.offline_units(src, wiring.host_stores(src, SystemClock()))
    write_units = wiring.offline_units(dst, wiring.host_stores(dst, SystemClock()))
    copy = RowCopy(_RUNNER, {})
    with read_units.read() as read, write_units.begin() as write:
        rows = HostIngestStore(src).carried_host_rows(transaction=read)
        HostIngestStore(dst).merge_host_rows(copy, rows, workspaces={}, transaction=write)
    return copy


def _destination_reads(tmp_path: Path, size: int) -> int:
    source, destination = _engine(tmp_path, f"source-{size}.db"), _engine(tmp_path, f"destination-{size}.db")
    _seed_host_rows(source, size)
    _seed_host_rows(destination, size)
    with capture_statements(destination) as statements:
        _merge(source, destination)
    assert not [sql for sql, _ in statements if sql.lstrip().upper().startswith("INSERT")]
    return len(statements)


def test_the_merge_reads_the_destination_flat_however_many_rows_it_already_holds(tmp_path: Path) -> None:
    assert _destination_reads(tmp_path, 2) == _destination_reads(tmp_path, 12)


def test_a_repeated_appended_row_collapses_onto_one_destination_row_both_source_keys_naming_it(tmp_path: Path) -> None:
    source, destination = _engine(tmp_path, "source.db"), _engine(tmp_path, "destination.db")
    with destination.begin() as conn:
        conn.execute(schema.external_usage_samples.insert().values(slug="other", sampled_at=_AT, payload=None))
    with source.begin() as conn:
        for _ in range(2):
            conn.execute(schema.external_usage_samples.insert().values(slug="s", sampled_at=_AT, payload=None))

    handle = _merge(source, destination)

    with destination.connect() as conn:
        held = conn.execute(
            sa.select(schema.external_usage_samples.c.id).where(schema.external_usage_samples.c.slug == "s")
        ).scalars()
        [appended] = list(held)
    assert handle.issued[schema.external_usage_samples.name] == {1: appended, 2: appended}
