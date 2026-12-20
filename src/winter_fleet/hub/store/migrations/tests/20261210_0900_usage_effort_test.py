"""The usage-effort revision adds a nullable ``usage_facts.effort``: a row from before it reads null, a write that names
none still lands, and the downgrade restores the parent's schema with every row kept."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component
_PARENT = "20261206_0900_chunk_demand"
_REVISION = "20261210_0900_usage_effort"
_AT = datetime(2026, 12, 1, tzinfo=UTC)


def _usage(chunk_id: str) -> dict[str, object]:
    return stamp(
        s.usage_facts,
        chunk_id=chunk_id,
        node_id="nd_1",
        epoch=1,
        runner_id="r-1",
        kind="spawn",
        model="m",
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        recorded_at=_AT,
    )


def _efforts(engine: sa.Engine) -> list[str | None]:
    with engine.connect() as conn:
        return list(conn.execute(sa.text("SELECT effort FROM usage_facts ORDER BY id")).scalars())


def test_an_old_row_reads_null_and_the_downgrade_keeps_every_row(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_AT)
        chunks = sa.Table("chunks", sa.MetaData(), autoload_with=conn)
        conn.execute(chunks.insert().values(stamp(s.chunks, chunk_id="ch_1", graph_id="gr_1", minted_at=_AT)))
        usage = sa.Table("usage_facts", sa.MetaData(), autoload_with=conn)
        conn.execute(usage.insert().values(_usage("ch_1")))

    runner.upgrade(_REVISION)

    assert _efforts(engine) == [None]
    with engine.begin() as conn:
        usage = sa.Table("usage_facts", sa.MetaData(), autoload_with=conn)
        conn.execute(usage.insert().values({**_usage("ch_1"), "effort": "high"}))
        conn.execute(usage.insert().values(_usage("ch_1")))
    assert _efforts(engine) == [None, "high", None]

    runner.downgrade(_PARENT)

    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM usage_facts")).scalar_one() == 3
    runner.upgrade(_REVISION)
    assert _efforts(engine) == [None, None, None]
    engine.dispose()
