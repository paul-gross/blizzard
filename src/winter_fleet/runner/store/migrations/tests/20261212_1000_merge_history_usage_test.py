"""Both deployed runner branches can cross the merge and round-trip."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component


@pytest.mark.parametrize("branch", ["20261210_1000_binding_history", "20261210_1000_usage_effort"])
def test_each_branch_reaches_the_combined_schema(runner_host: RunnerHost, branch: str) -> None:
    config = runner_host("20261207_1000_binding_release")
    migration = runtime.migration_runner(config)
    migration.upgrade(branch)
    migration.upgrade("head")
    engine = create_engine_from_url(config.db_url)
    inspector = sa.inspect(engine)
    assert "history" in {c["name"] for c in inspector.get_columns("binding_targets")}
    assert "effort" in {c["name"] for c in inspector.get_columns("usage_facts")}
    migration.downgrade("20261207_1000_binding_release")
    migration.upgrade("head")
    engine.dispose()
