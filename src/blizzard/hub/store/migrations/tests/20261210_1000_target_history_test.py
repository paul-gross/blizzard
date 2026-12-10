"""Captured target history migration preserves existing targets across upgrade and downgrade."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import migrate_to

pytestmark = [pytest.mark.component]

_PARENT = "20261210_0900_repository_history"
_REVISION = "20261210_1000_target_history"


def test_existing_targets_default_to_any_and_survive_downgrade(tmp_path: Path) -> None:
    runner, engine = migrate_to(tmp_path, _PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys = OFF"))
        conn.execute(
            sa.text(
                "INSERT INTO chunk_repository_targets "
                "(chunk_id, repository_id, base_branch, inherited, captured_at, tenant_id) "
                "VALUES ('chk_1', 'repo_1', 'main', 1, '2026-12-10 00:00:00', 'tenant_1')"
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
