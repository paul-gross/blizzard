"""Repair stores stamped at the CI revision without its repository-target ancestors."""

from __future__ import annotations

from datetime import datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.historical_hub_cases import seed_chunk, seed_repository
from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot

pytestmark = pytest.mark.component

_PARENT = "20261111_0900_allow_no_ci"
_REVISION = "20261112_0900_repair_repository_targets"
_TABLE = "chunk_repository_targets"


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def test_repair_old_shape_and_repeat(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    expected = _snapshot(engine)
    tenant, project = seed_repository(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"DROP TABLE {_TABLE}"))
        conn.execute(sa.text("ALTER TABLE project_repository_links DROP COLUMN base_branch"))
    insert(engine, "project_repository_links", [{"project_id": project, "repository_id": "repo", "tenant_id": tenant}])

    runner.upgrade(_REVISION)
    assert _snapshot(engine) == expected
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT base_branch FROM project_repository_links")).all() == [(None,)]

    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
    runner.upgrade(_REVISION)
    assert _snapshot(engine) == expected


def test_normal_store_and_downgrade_preserve_schema_and_data(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant, project = seed_repository(engine)
    seed_chunk(engine, tenant, project)
    insert(
        engine,
        "chunk_repository_targets",
        [
            {
                "chunk_id": "chunk",
                "repository_id": "repo",
                "base_branch": "main",
                "inherited": True,
                "captured_at": datetime(2026, 11, 12),
                "tenant_id": tenant,
            }
        ],
    )
    before = _snapshot(engine)
    runner.upgrade(_REVISION)
    runner.downgrade(_PARENT)
    assert _snapshot(engine) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text(f"SELECT base_branch FROM {_TABLE}")).scalar_one() == "main"
    runner.upgrade(_REVISION)
    assert _snapshot(engine) == before
