"""An existing lease and nudge fact read NULL budget and generation, and keep their rows across both directions."""

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.migrations.store_backends import RunnerHost

pytestmark = pytest.mark.component
_PARENT = "20261214_1000_lease_time_limit"
_REVISION = "20261214_1100_produces_nudges"


def test_existing_rows_read_no_budget_and_no_generation(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO lease_context (runner_id, lease_id, chunk_id, graph_id, node_id, node_name, "
                    "retries_max, recorded_at) VALUES ('r','l','c','g','n','build',5,'2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO nudge_facts (runner_id, lease_id, epoch, nudged_at) "
                    "VALUES ('r','l',1,'2026-01-01 00:00:00')"
                )
            )
        migration.upgrade(_REVISION)
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT retries_max, nudges FROM lease_context")).all() == [(5, None)]
            assert conn.execute(sa.text("SELECT epoch, exit_generation FROM nudge_facts")).all() == [(1, None)]
        migration.downgrade(_PARENT)
        inspector = sa.inspect(engine)
        assert "nudges" not in {c["name"] for c in inspector.get_columns("lease_context")}
        assert "exit_generation" not in {c["name"] for c in inspector.get_columns("nudge_facts")}
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT retries_max FROM lease_context")).scalar_one() == 5
            assert conn.execute(sa.text("SELECT epoch FROM nudge_facts")).scalar_one() == 1
    finally:
        engine.dispose()
