"""The credentials revision: the three credential tables come out as ``src/winter_fleet/hub/store/schema.py`` declares
them, the two ``credential_id`` columns it adds being reshaped by a later revision; a re-run changes nothing; and the downgrade restores the parent
store exactly, after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.historical_hub_cases import peer_engine
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store import schema

pytestmark = [pytest.mark.component]

_PARENT = "20261113_0900_repair_hub_locks"
_REVISION = "20261113_0900_credentials"
_TOUCHED = (
    "credentials",
    "credential_former_slugs",
    "credential_lifecycle_facts",
)


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def test_the_touched_tables_match_the_declared_schema(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    _, engine = migrated_hub(_REVISION)
    with peer_engine(store_backend, store_selection, tmp_path) as declared:
        schema.metadata.create_all(declared)
        migrated, wanted = _snapshot(engine), _snapshot(declared)

    assert {table: migrated[table] for table in _TOUCHED} == {table: wanted[table] for table in _TOUCHED}


def test_a_rerun_over_a_store_already_reshaped_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    reshaped = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == reshaped


def test_the_downgrade_restores_the_store_exactly(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = _snapshot(engine)
    runner.upgrade(_REVISION)
    after = _snapshot(engine)

    runner.downgrade(_PARENT)

    assert _snapshot(engine) == before
    runner.upgrade(_REVISION)
    assert _snapshot(engine) == after
