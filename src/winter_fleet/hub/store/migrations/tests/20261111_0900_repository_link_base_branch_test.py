"""The repository-link-base-branch revision: ``project_repository_links`` gains a nullable ``base_branch`` as
``src/winter_fleet/hub/store/schema.py`` declares it; an existing link survives reading null, so it inherits; a re-run
changes nothing; and the downgrade restores the parent store exactly, after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.historical_hub_cases import peer_engine, seed_repository
from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store import schema as s

pytestmark = [pytest.mark.component]

_PARENT = "20261109_0900_urgency_references"
_REVISION = "20261111_0900_repository_link_base_branch"


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _columns(engine: sa.Engine) -> dict[str, bool]:
    return {c["name"]: bool(c["nullable"]) for c in sa.inspect(engine).get_columns("project_repository_links")}


def test_an_existing_link_reads_a_null_base_branch(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant, project = seed_repository(engine)
    insert(engine, "project_repository_links", [{"project_id": project, "repository_id": "repo", "tenant_id": tenant}])

    runner.upgrade(_REVISION)

    assert _columns(engine)["base_branch"] is True
    with engine.connect() as conn:
        held = conn.execute(sa.text("SELECT base_branch FROM project_repository_links")).scalars().all()
    assert held == [None]


def test_the_new_column_matches_the_declared_schema(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    _, engine = migrated_hub("head")
    with peer_engine(store_backend, store_selection, tmp_path) as declared:
        s.metadata.create_all(declared)
        assert _columns(engine)["base_branch"] == _columns(declared)["base_branch"]


def test_a_rerun_over_a_store_already_reshaped_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    schema = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == schema


def test_the_downgrade_restores_the_store_exactly(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = _snapshot(engine)
    runner.upgrade(_REVISION)

    runner.downgrade(_PARENT)

    assert _snapshot(engine) == before
    runner.upgrade(_REVISION)
    assert "base_branch" in _columns(engine)
