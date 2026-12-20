"""The lease-less release journal migrates without disturbing existing rows."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261206_1000_binding_recovery"
_REVISION = "20261207_1000_binding_release"


def test_upgrade_downgrade_and_rerun(runner_host: RunnerHost) -> None:
    config = runner_host()
    migration = runtime.migration_runner(config)
    migration.downgrade(_PARENT)
    engine = create_engine_from_url(config.db_url)
    migration.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM binding_release_intents")).scalar_one() == 0
        assert conn.execute(sa.text("SELECT count(*) FROM binding_release_completions")).scalar_one() == 0
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
    migration.upgrade(_REVISION)
    migration.downgrade(_PARENT)
    assert "binding_release_intents" not in sa.inspect(engine).get_table_names()
    assert "binding_release_completions" not in sa.inspect(engine).get_table_names()
    migration.upgrade(_REVISION)
    engine.dispose()
