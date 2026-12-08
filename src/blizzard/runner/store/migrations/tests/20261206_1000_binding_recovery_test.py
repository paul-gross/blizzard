"""The journal migration preserves existing data and can be rerun."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.config_inputs import init_host

pytestmark = pytest.mark.component
_PARENT = "20261124_1000_transcript_payload_bytes"
_REVISION = "20261206_1000_binding_recovery"


def test_upgrade_downgrade_and_rerun(tmp_path: Path) -> None:
    config = init_host(tmp_path)
    migration = runtime.migration_runner(config)
    migration.downgrade(_PARENT)
    engine = create_engine_from_url(config.db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO runner_identity (runner_id, runner_name, registered_at) VALUES ('a', 'a', '2026-01-01')"
            )
        )
    migration.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM runner_identity")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT count(*) FROM binding_recoveries")).scalar_one() == 0
        assert conn.execute(sa.text("SELECT count(*) FROM binding_recovery_completions")).scalar_one() == 0
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
    migration.upgrade(_REVISION)
    migration.downgrade(_PARENT)
    assert "binding_recoveries" not in sa.inspect(engine).get_table_names()
    assert "binding_recovery_completions" not in sa.inspect(engine).get_table_names()
    migration.upgrade(_REVISION)
    assert "binding_recoveries" in sa.inspect(engine).get_table_names()
    assert "binding_recovery_completions" in sa.inspect(engine).get_table_names()
    engine.dispose()
