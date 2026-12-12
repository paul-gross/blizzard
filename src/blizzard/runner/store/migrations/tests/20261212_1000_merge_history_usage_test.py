"""Both deployed runner branches can cross the merge and round-trip."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.config_inputs import init_host

pytestmark = pytest.mark.component


@pytest.mark.parametrize("branch", ["20261210_1000_binding_history", "20261210_1000_usage_effort"])
def test_each_branch_reaches_the_combined_schema(tmp_path: Path, branch: str) -> None:
    config = init_host(tmp_path)
    migration = runtime.migration_runner(config)
    migration.downgrade("20261207_1000_binding_release")
    migration.upgrade(branch)
    migration.upgrade("head")
    engine = create_engine_from_url(config.db_url)
    inspector = sa.inspect(engine)
    assert "history" in {c["name"] for c in inspector.get_columns("binding_targets")}
    assert "effort" in {c["name"] for c in inspector.get_columns("usage_facts")}
    migration.downgrade("20261207_1000_binding_release")
    migration.upgrade("head")
    engine.dispose()
