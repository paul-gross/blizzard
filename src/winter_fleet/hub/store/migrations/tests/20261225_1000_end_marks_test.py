"""End marks are absent on older mints and downgrade preserves their graph marks."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot

pytestmark = [pytest.mark.component]

_PARENT = "20261225_0900_step_starts"
_REVISION = "20261225_1000_end_marks"


def test_end_marks_round_trip(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    insert(engine, "tenants", [{"tenant_id": "ten_a", "name": "marks"}])
    insert(engine, "graphs", [{"tenant_id": "ten_a", "graph_id": "gr_a", "emoji": "🚀"}])
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT done_emoji, done_icon_digest, stopped_emoji, stopped_icon_digest FROM graphs") == [
        (None, None, None, None)
    ]
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE graphs SET stopped_emoji = '🛑'"))
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT stopped_emoji FROM graphs") == [("🛑",)]
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    assert query(engine, "SELECT graph_id, emoji FROM graphs") == [("gr_a", "🚀")]
