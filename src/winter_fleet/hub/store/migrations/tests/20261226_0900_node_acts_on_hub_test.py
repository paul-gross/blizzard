"""Existing graph nodes read as not acting on the hub, and the column walks back down."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub

pytestmark = [pytest.mark.component]
_PARENT = "20261226_0900_named_leases"
_REVISION = "20261226_0900_node_acts_on_hub"


def _columns(engine: sa.Engine) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(engine).get_columns("graph_nodes")}


def test_upgrade_reads_existing_nodes_as_false_and_is_reversible(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = "ten_acts"
    insert(engine, "tenants", [{"tenant_id": tenant, "name": "acts_on_hub"}])
    insert(engine, "graphs", [{"tenant_id": tenant, "graph_id": "gr_a"}])
    insert(engine, "graph_nodes", [{"tenant_id": tenant, "graph_id": "gr_a", "node_id": "nd_a"}])
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT acts_on_hub FROM graph_nodes WHERE tenant_id = :t", t=tenant) == [(False,)]
    insert(engine, "graph_nodes", [{"tenant_id": tenant, "graph_id": "gr_a", "node_id": "nd_b", "acts_on_hub": True}])
    runner.downgrade(_PARENT)
    assert "acts_on_hub" not in _columns(engine)
    runner.upgrade(_REVISION)
    assert "acts_on_hub" in _columns(engine)
    rows = query(engine, "SELECT node_id, acts_on_hub FROM graph_nodes WHERE tenant_id = :t ORDER BY node_id", t=tenant)
    assert rows == [("nd_a", False), ("nd_b", False)]
