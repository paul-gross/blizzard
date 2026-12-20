"""The cadences revision: four empty tables are created as ``src/winter_fleet/hub/store/schema.py`` declares them, a re-run
changes nothing, and the downgrade restores the parent store exactly, after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import Backend, MigratedHub, Selection, hub_stores
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store import schema as s

pytestmark = [pytest.mark.component]

_PARENT = "20261105_1200_forge_references_required"
_CADENCES = "20261105_1300_cadences"
_CREATED = ("cadences", "cadence_chores", "cadence_chore_scopes", "cadence_lifecycle_facts")


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _created(engine: sa.Engine) -> dict[str, object]:
    snapshot = _snapshot(engine)
    return {table: snapshot[table] for table in _CREATED}


def test_the_upgrade_creates_the_tables_as_the_schema_declares(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    runner, engine = migrated_hub(_PARENT)
    runner.upgrade(_CADENCES)
    with hub_stores(store_backend, tmp_path / "declared", store_selection.postgres_url) as peer:
        _, declared = peer("head")
        s.metadata.drop_all(declared)
        s.metadata.create_all(declared)
        # This column belongs to the later urgency-references revision, not the cadences revision.
        with declared.begin() as conn:
            conn.execute(sa.text("ALTER TABLE cadence_chores DROP COLUMN urgency_id"))
        assert _created(engine) == _created(declared)
    with engine.connect() as conn:
        for table in _CREATED:
            assert conn.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar() == 0


def test_a_rerun_over_a_store_already_holding_the_tables_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_CADENCES)
    schema = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_CADENCES)

    assert _snapshot(engine) == schema


def test_the_downgrade_restores_the_parent_store_and_the_upgrade_runs_again(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = _snapshot(engine)
    runner.upgrade(_CADENCES)
    after = _snapshot(engine)

    runner.downgrade(_PARENT)

    assert runner.current_revision() == _PARENT
    assert _snapshot(engine) == before
    runner.upgrade(_CADENCES)
    assert runner.current_revision() == _CADENCES
    assert _snapshot(engine) == after
