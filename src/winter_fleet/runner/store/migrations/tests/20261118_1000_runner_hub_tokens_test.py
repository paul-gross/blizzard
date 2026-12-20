"""The sealed-token table is additive across upgrade, downgrade, re-upgrade and re-entry."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.runner import runtime as runner_runtime

pytestmark = [pytest.mark.component]

_PARENT = "20261118_1000_host_settings"
_REVISION = "20261118_1000_runner_hub_tokens"
_TABLE = "runner_hub_tokens"
_INSERT = sa.text(
    "INSERT INTO runner_hub_tokens (runner_id, ciphertext, nonce, key_id, revision, updated_at)"
    " VALUES ('rn_a', 'c', 'n', 'k', 1, '2026-01-01')"
)


def _parent(runner_host: RunnerHost) -> tuple[MigrationRunner, sa.Engine]:
    config = runner_host(_PARENT)
    migration = runner_runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO runner_identity (runner_id, runner_name, registered_at) VALUES ('rn_a', 'a', '2026-01-01')"
            )
        )
    return migration, engine


def test_upgrade_downgrade_reupgrade_keeps_other_rows(runner_host: RunnerHost) -> None:
    migration, engine = _parent(runner_host)
    try:
        assert _TABLE not in sa.inspect(engine).get_table_names()
        migration.upgrade(_REVISION)
        assert _TABLE in sa.inspect(engine).get_table_names()
        with engine.begin() as conn:
            conn.execute(_INSERT)
        migration.downgrade(_PARENT)
        assert _TABLE not in sa.inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT runner_name FROM runner_identity")).scalar_one() == "a"
        migration.upgrade(_REVISION)
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT count(*) FROM runner_hub_tokens")).scalar_one() == 0
    finally:
        engine.dispose()


def test_upgrade_reentry_keeps_tokens(runner_host: RunnerHost) -> None:
    migration, engine = _parent(runner_host)
    try:
        migration.upgrade(_REVISION)
        with engine.begin() as conn:
            conn.execute(_INSERT)
            conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
        migration.upgrade(_REVISION)
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT revision FROM runner_hub_tokens")).scalar_one() == 1
    finally:
        engine.dispose()
