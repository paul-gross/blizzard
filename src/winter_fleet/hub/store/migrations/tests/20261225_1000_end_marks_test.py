"""Only marks frozen at mint survive a downgrade and re-upgrade."""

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
    old = {"tenant_id": "ten_a", "emoji": "🚀", "definition_yaml": "ends: {done: {emoji: '✅'}}"}
    insert(engine, "graphs", [{**old, "graph_id": "gr_a"}])
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT done_emoji, done_icon_digest, stopped_emoji, stopped_icon_digest FROM graphs") == [
        (None, None, None, None)
    ]
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    runner.upgrade(_REVISION)
    expanded = schema_snapshot(engine, exemptions={}, name_exemptions={})
    insert(
        engine,
        "graphs",
        [
            {**old, "graph_id": "gr_b", "done_emoji": "✅", "stopped_icon_digest": "a" * 64},
            {**old, "graph_id": "gr_c", "done_icon_digest": "b" * 64, "stopped_emoji": "🛑"},
        ],
    )
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))
    runner.upgrade(_REVISION)
    runner.downgrade(_PARENT)
    insert(engine, "graphs", [{**old, "graph_id": "gr_d"}])
    runner.upgrade(_REVISION)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == expanded
    assert query(
        engine,
        "SELECT graph_id, emoji, done_emoji, done_icon_digest, stopped_emoji, stopped_icon_digest "
        "FROM graphs ORDER BY graph_id",
    ) == [
        ("gr_a", "🚀", None, None, None, None),
        ("gr_b", "🚀", "✅", None, None, "a" * 64),
        ("gr_c", "🚀", None, "b" * 64, "🛑", None),
        ("gr_d", "🚀", None, None, None, None),
    ]
