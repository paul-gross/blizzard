"""Captured target history migration preserves existing targets across upgrade and downgrade."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import default_tenant, seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = [pytest.mark.component]

_PARENT = "20261210_0900_repository_history"
_REVISION = "20261210_1000_target_history"


def test_existing_targets_default_to_any_and_survive_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    tenant = str(default_tenant(engine))
    insert(engine, "forges", [{"forge_id": "f", "tenant_id": tenant, "slug": "f", "kind": "github"}])
    insert(engine, "secrets", [{"name": "s", "tenant_id": tenant}])
    insert(
        engine,
        "repositories",
        [
            {
                "repository_id": "repo_1",
                "slug": "r",
                "owner": "o",
                "repo": "r",
                "base_branch": "main",
                "secret_name": "s",
                "tenant_id": tenant,
                "forge_id": "f",
            }
        ],
    )
    at = datetime(2026, 12, 10, tzinfo=UTC)
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=at)
        chunks = sa.Table("chunks", sa.MetaData(), autoload_with=conn)
        conn.execute(chunks.insert().values(stamp(s.chunks, chunk_id="chk_1", graph_id="gr_1", minted_at=at)))
        targets = sa.Table("chunk_repository_targets", sa.MetaData(), autoload_with=conn)
        conn.execute(
            targets.insert().values(
                chunk_id="chk_1",
                repository_id="repo_1",
                base_branch="main",
                inherited=True,
                captured_at=at,
                tenant_id=tenant,
            )
        )

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT base_branch, history FROM chunk_repository_targets")).all() == [
            ("main", "any")
        ]

    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT base_branch FROM chunk_repository_targets")).scalars().all() == ["main"]

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT history FROM chunk_repository_targets")).scalars().all() == ["any"]
