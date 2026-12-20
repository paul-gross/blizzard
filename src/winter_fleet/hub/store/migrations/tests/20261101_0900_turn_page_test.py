"""Turn-page index is additive and reversible without changing existing turns."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub

pytestmark = pytest.mark.component

_PARENT = "20261030_0900_park_wait"
_REVISION = "20261101_0900_turn_page"
_INDEX = "ix_hub_turns_tenant_submission_turn"


def test_upgrade_downgrade_and_reupgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    insert(engine, "tenants", [{"tenant_id": "tenant_1", "name": "tenant_1"}])
    insert(engine, "projects", [{"project_id": "prj_1", "tenant_id": "tenant_1", "slug": "p", "name": "p"}])
    insert(engine, "graphs", [{"graph_id": "gr_1", "tenant_id": "tenant_1"}])
    insert(engine, "chunks", [{"chunk_id": "ch_1", "graph_id": "gr_1", "tenant_id": "tenant_1", "project_id": "prj_1"}])
    insert(engine, "flow_submissions", [{"submission_id": "sub_1", "chunk_id": "ch_1", "tenant_id": "tenant_1"}])
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO hub_turns (tenant_id, turn_id, submission_id, started_at, ended_at, outcome) "
                "VALUES ('tenant_1', 'turn_1', 'sub_1', '2026-10-30', '2026-10-31', 'interrupted')"
            )
        )

    def indexes() -> dict[str | None, list[str | None]]:
        return {index["name"]: index["column_names"] for index in sa.inspect(engine).get_indexes("hub_turns")}

    assert _INDEX not in indexes()
    runner.upgrade(_REVISION)
    assert indexes()[_INDEX] == ["tenant_id", "submission_id", "turn_id"]
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT turn_id, outcome FROM hub_turns")).all() == [("turn_1", "interrupted")]
    runner.downgrade(_PARENT)
    assert _INDEX not in indexes()
    runner.upgrade(_REVISION)
    assert indexes()[_INDEX] == ["tenant_id", "submission_id", "turn_id"]
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT turn_id, outcome FROM hub_turns")).all() == [("turn_1", "interrupted")]
