"""The runner-requeue-notes revision: ``runner_requeue_notes`` is created as its historical schema declares it; a
re-run changes nothing; and the downgrade restores the parent store exactly, after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.historical_hub_cases import peer_engine
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.foundation.store.utc import UtcDateTime

pytestmark = [pytest.mark.component]

_PARENT = "20261215_1000_event_log_keyset_indexes"
_REVISION = "20261215_1000_runner_requeue_notes"
_TABLE = "runner_requeue_notes"


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _shape(
    engine: sa.Engine,
) -> tuple[dict[str, tuple[str, bool]], list[tuple[str, ...]], list[tuple[tuple[str, ...], str, tuple[str, ...]]]]:
    inspector = sa.inspect(engine)
    columns = {c["name"]: (str(c["type"]), bool(c["nullable"])) for c in inspector.get_columns(_TABLE)}
    indexes = sorted(tuple(str(name) for name in i["column_names"]) for i in inspector.get_indexes(_TABLE))
    foreign_keys = sorted(
        (tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
        for fk in inspector.get_foreign_keys(_TABLE)
    )
    return columns, indexes, foreign_keys


def test_the_table_matches_the_historical_schema(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    _, engine = migrated_hub(_REVISION)
    with peer_engine(store_backend, store_selection, tmp_path) as declared:
        metadata = sa.MetaData()
        sa.Table("chunks", metadata, sa.Column("chunk_id", sa.String, primary_key=True))
        sa.Table("tenants", metadata, sa.Column("tenant_id", sa.String, primary_key=True))
        table = sa.Table(
            _TABLE,
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("chunk_id", sa.String, nullable=False),
            sa.Column("runner_id", sa.String, nullable=False),
            sa.Column("requeued_at", UtcDateTime, nullable=False),
            sa.Column("note", sa.Text, nullable=False),
            sa.Column("recorded_at", UtcDateTime, nullable=False),
            sa.Column("tenant_id", sa.String, nullable=False),
            sa.ForeignKeyConstraint(["chunk_id"], ["chunks.chunk_id"]),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="fk_runner_requeue_notes_tenant_id"),
        )
        sa.Index("ix_runner_requeue_notes_tenant_chunk_id", table.c.tenant_id, table.c.chunk_id)
        metadata.create_all(declared)
        assert _shape(engine) == _shape(declared)


def test_a_rerun_over_a_store_already_reshaped_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    schema = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == schema


def test_the_downgrade_restores_the_store_exactly(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = _snapshot(engine)
    runner.upgrade(_REVISION)

    runner.downgrade(_PARENT)

    assert _snapshot(engine) == before
    runner.upgrade(_REVISION)
    assert sa.inspect(engine).has_table(_TABLE)
