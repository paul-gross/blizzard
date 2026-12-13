"""The slot table's drop removes its rows, and the downgrade leaves the table as it stood, empty."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub

pytestmark = pytest.mark.component

_PARENT = "20261101_0900_turn_page"
_REVISION = "20261102_0900_drop_hub_exec_slot"
_TABLE = "hub_exec_slot"
_INDEX = "ix_hub_exec_slot_tenant_id"


def test_upgrade_downgrade_and_reupgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    insert(engine, "tenants", [{"tenant_id": "tenant_1", "name": "tenant_1"}])
    insert(engine, "projects", [{"project_id": "prj_1", "tenant_id": "tenant_1", "slug": "p", "name": "p"}])
    insert(engine, "graphs", [{"graph_id": "gr_1", "tenant_id": "tenant_1"}])
    insert(engine, "chunks", [{"chunk_id": "ch_1", "graph_id": "gr_1", "tenant_id": "tenant_1", "project_id": "prj_1"}])
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO hub_exec_slot (slot_id, holder_chunk_id, node_id, acquired_at, tenant_id) "
                "VALUES ('hes_1', 'ch_1', 'nd_1', '2026-10-30', 'tenant_1')"
            )
        )

    def present() -> bool:
        return sa.inspect(engine).has_table(_TABLE)

    assert present()
    runner.upgrade(_REVISION)
    assert not present()
    runner.downgrade(_PARENT)
    inspector = sa.inspect(engine)
    assert present()
    assert [c["name"] for c in inspector.get_columns(_TABLE)] == [
        "slot_id",
        "holder_chunk_id",
        "node_id",
        "acquired_at",
        "released_at",
        "tenant_id",
    ]
    assert inspector.get_pk_constraint(_TABLE)["constrained_columns"] == ["slot_id"]
    assert {i["name"]: i["column_names"] for i in inspector.get_indexes(_TABLE)} == {_INDEX: ["tenant_id"]}
    assert {tuple(fk["constrained_columns"]): fk["referred_table"] for fk in inspector.get_foreign_keys(_TABLE)} == {
        ("holder_chunk_id",): "chunks",
        ("tenant_id",): "tenants",
    }
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM hub_exec_slot")).scalar() == 0
    runner.upgrade(_REVISION)
    assert not present()
