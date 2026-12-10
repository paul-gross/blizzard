"""Existing held targets acquire the permissive history default."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.config_inputs import init_host

pytestmark = pytest.mark.component
_PARENT = "20261207_1000_binding_release"
_REVISION = "20261210_1000_binding_history"


def test_existing_targets_default_and_migration_is_reversible(tmp_path: Path) -> None:
    config = init_host(tmp_path)
    migration = runtime.migration_runner(config)
    migration.downgrade(_PARENT)
    engine = create_engine_from_url(config.db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO env_bindings (id, chunk_id, environment_id, workdir, bound_at, runner_id) "
                "VALUES (1, 'ch', 'e', '/e', '2026-01-01', 'r')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO binding_targets (binding_id, repository_id, repository_slug, owner, repo, "
                "base_branch, inherited, runner_id) VALUES (1, 'rp', 'repo', 'acme', 'repo', 'main', false, 'r')"
            )
        )
    migration.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT history FROM binding_targets")).scalar_one() == "any"
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
    migration.upgrade(_REVISION)
    migration.downgrade(_PARENT)
    assert "history" not in {c["name"] for c in sa.inspect(engine).get_columns("binding_targets")}
    migration.upgrade(_REVISION)
    engine.dispose()
