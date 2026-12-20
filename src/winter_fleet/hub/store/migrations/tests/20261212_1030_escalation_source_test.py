"""Legacy escalation rows keep their original detail without inventing a source."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant, seed_chunk, seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component
_PARENT = "20261212_1020"
_REVISION = "20261212_1030"


def test_escalation_source_upgrade_retry_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = default_tenant(engine)
    now = datetime(2026, 12, 12, tzinfo=UTC)
    table = s.escalations
    with engine.begin() as conn:
        seed_graph(conn, "gr", at=now)
        seed_chunk(conn, "ch", graph_id="gr", at=now)
        conn.execute(table.insert().values(stamp(table, chunk_id="ch", epoch=1, detail="legacy", recorded_at=now)))
        conn.execute(sa.text("ALTER TABLE escalations ADD COLUMN source_node_id VARCHAR"))
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        query = sa.select(table.c.source_node_id, table.c.choice, table.c.detail).where(table.c.tenant_id == tenant)
        assert conn.execute(query).one() == (None, None, "legacy")
    runner.downgrade(_PARENT)
    with engine.connect() as conn:
        assert {"source_node_id", "choice"}.isdisjoint(c["name"] for c in sa.inspect(conn).get_columns(table.name))
        assert conn.scalar(sa.select(table.c.detail).where(table.c.tenant_id == tenant)) == "legacy"
