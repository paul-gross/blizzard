"""Existing repositories and older writers default to unrestricted history."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import migrate_to

pytestmark = pytest.mark.component
_PARENT = "20261207_0900_transition_finish_order_indexes"
_REVISION = "20261210_0900_repository_history"


def test_existing_and_old_writer_rows_default_and_downgrade(tmp_path: Path) -> None:
    runner, engine = migrate_to(tmp_path, _PARENT)
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys = OFF"))
        conn.execute(
            sa.text(
                "INSERT INTO repositories (repository_id, slug, name, owner, repo, base_branch, secret_name, "
                "revision, created_at, created_by, tenant_id, forge_id) VALUES "
                "('r', 'r', 'r', 'o', 'r', 'main', 's', 1, '2026-11-11', 'u', 't', 'f')"
            )
        )
    runner.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT history FROM repositories")).scalar_one() == "any"
        conn.execute(sa.text("UPDATE repositories SET history = 'linear'"))
    runner.downgrade(_PARENT)
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT history FROM repositories")).scalar_one() == "any"
