"""The usage-effort revision adds a nullable ``usage_facts.effort``: a row from before it reads null, and the downgrade
drops the column with every row kept.

Stores are seeded from SQL written against the parent revision's shape, never from
``src/winter_fleet/runner/store/schema.py``, whose tables keep changing shape after this revision."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from tests.support.runner_scope_seeding import T0
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
RUNNER_ID = "runner_id-1"
_PARENT = "20261207_1000_binding_release"
_REVISION = "20261210_1000_usage_effort"


def _columns(engine: sa.Engine) -> set[str]:
    return {c["name"] for c in sa.inspect(engine).get_columns("usage_facts")}


def test_an_old_row_reads_null_and_the_downgrade_keeps_every_row(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        before = _columns(engine)
        with engine.begin() as conn:
            conn.execute(
                sa.text("INSERT INTO runner_identity (runner_id, runner_name, registered_at) VALUES (:id, :id, :at)"),
                {"id": RUNNER_ID, "at": "2026-01-01"},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO usage_facts (lease_id, chunk_id, node_id, epoch, generation, kind, model, input_tokens,"
                    " output_tokens, cache_read_tokens, cache_create_tokens, cost_is_share, recorded_at, runner_id)"
                    " VALUES ('ls_1', 'ch_1', 'nd_1', 1, 1, 'spawn', 'm', 1, 1, 0, 0, true, :at, 'runner_id-1')"
                ),
                {"at": T0.isoformat()},
            )

        migration.upgrade(_REVISION)

        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT effort FROM usage_facts")).scalars().all() == [None]

        migration.downgrade(_PARENT)

        assert _columns(engine) == before
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT count(*) FROM usage_facts")).scalar_one() == 1
        migration.upgrade(_REVISION)
        assert "effort" in _columns(engine)
    finally:
        engine.dispose()
