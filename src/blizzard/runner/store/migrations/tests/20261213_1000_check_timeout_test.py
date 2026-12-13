"""A lease without a frozen timeout keeps its retry budget across both directions."""

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.migrations.store_backends import RunnerHost

pytestmark = pytest.mark.component
_PARENT = "20261212_1200_store_locks"
_REVISION = "20261213_1000_check_timeout"


def test_existing_lease_has_no_frozen_timeout(runner_host: RunnerHost) -> None:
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
        migration.upgrade(_REVISION)
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT retries_max, checks_timeout_seconds FROM lease_context")).all() == [
                (5, None)
            ]
        migration.downgrade(_PARENT)
        assert "checks_timeout_seconds" not in {c["name"] for c in sa.inspect(engine).get_columns("lease_context")}
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT retries_max FROM lease_context")).scalar_one() == 5
    finally:
        engine.dispose()
