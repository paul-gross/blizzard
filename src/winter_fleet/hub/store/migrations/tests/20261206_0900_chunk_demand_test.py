"""Demand expands populated stores and old writers remain compatible."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component
_PARENT = "20261129_0900_subscription_fingerprint"
_REVISION = "20261206_0900_chunk_demand"


def test_populated_upgrade_and_old_writer(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=datetime(2026, 11, 1, tzinfo=UTC))
        chunks = sa.Table("chunks", sa.MetaData(), autoload_with=conn)
        conn.execute(
            chunks.insert().values(
                stamp(s.chunks, chunk_id="ch_1", graph_id="gr_1", minted_at=datetime(2026, 11, 1, tzinfo=UTC))
            )
        )
    runner.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT environments_wanted FROM chunks")).scalar_one() == 1
        chunks = sa.Table("chunks", sa.MetaData(), autoload_with=conn)
        conn.execute(
            chunks.insert().values(
                stamp(s.chunks, chunk_id="ch_2", graph_id="gr_1", minted_at=datetime(2026, 11, 1, tzinfo=UTC))
            )
        )
        assert conn.execute(sa.text("SELECT environments_wanted FROM chunks ORDER BY chunk_id")).scalars().all() == [
            1,
            1,
        ]
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT chunk_id FROM chunks ORDER BY chunk_id")).scalars().all() == [
            "ch_1",
            "ch_2",
        ]
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT environments_wanted FROM chunks ORDER BY chunk_id")).scalars().all() == [
            1,
            1,
        ]
