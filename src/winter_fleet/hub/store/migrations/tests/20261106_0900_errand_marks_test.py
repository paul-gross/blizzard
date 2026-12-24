"""The errand-marks revision: ``work_item_runs`` gains nullable ``cadence_id`` and ``chore_id`` and a tenant-led index
over ``(tenant_id, chore_id, scope_id)``, ``routine_scopes`` gains a nullable ``linked_at``, all as
``src/winter_fleet/hub/store/schema.py`` declares them; existing rows survive reading null; a re-run changes nothing; and the
downgrade restores the parent store exactly, after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection, hub_stores
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store import schema as s

pytestmark = [pytest.mark.component]

_PARENT = "20261105_1300_cadences"
_REVISION = "20261106_0900_errand_marks"
_RESHAPED = ("work_item_runs", "routine_scopes")
#: Indexes on the reshaped tables a later revision adds, which the declared schema holds and this revision does not.
_LATER_INDEXES = ("ix_work_item_runs_tenant_project",)


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _seed(engine: sa.Engine) -> None:
    insert(engine, "tenants", [{"tenant_id": "tenant_1", "name": "tenant_1"}])
    insert(engine, "projects", [{"project_id": "prj_1", "tenant_id": "tenant_1", "slug": "p", "name": "p"}])
    insert(engine, "scopes", [{"scope_id": "sc_1", "tenant_id": "tenant_1", "project_id": "prj_1", "slug": "scope"}])
    insert(
        engine,
        "routines",
        [
            {
                "routine_id": "rtn_1",
                "tenant_id": "tenant_1",
                "project_id": "prj_1",
                "default_scope_id": "sc_1",
                "name": "sweep",
                "slug": "sweep",
            }
        ],
    )
    insert(engine, "work_items", [{"work_item_id": "wi_1", "tenant_id": "tenant_1", "project_id": "prj_1"}])
    insert(
        engine,
        "work_item_runs",
        [
            {
                "work_item_id": "wi_1",
                "routine_name": "sweep",
                "scope_id": "sc_1",
                "mode": "full",
                "tenant_id": "tenant_1",
                "project_id": "prj_1",
            }
        ],
    )
    insert(engine, "routine_scopes", [{"routine_id": "rtn_1", "scope_id": "sc_1", "tenant_id": "tenant_1"}])


def test_the_upgrade_reshapes_both_tables_as_the_schema_declares(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    runner, engine = migrated_hub(_PARENT)
    runner.upgrade(_REVISION)
    with hub_stores(store_backend, tmp_path / "declared", store_selection.postgres_url) as peer:
        _, declared = peer("head")
        s.metadata.drop_all(declared)
        s.metadata.create_all(declared)
        with declared.begin() as conn:
            for name in _LATER_INDEXES:
                conn.execute(sa.text(f"DROP INDEX {name}"))
        migrated, wanted = _snapshot(engine), _snapshot(declared)
        assert {t: migrated[t] for t in _RESHAPED} == {t: wanted[t] for t in _RESHAPED}
    indexes = {i["name"]: i["column_names"] for i in sa.inspect(engine).get_indexes("work_item_runs")}
    assert indexes["ix_work_item_runs_tenant_chore_scope"] == ["tenant_id", "chore_id", "scope_id"]


def test_existing_rows_survive_reading_null(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)

    with engine.connect() as conn:
        run = conn.execute(sa.text("SELECT work_item_id, cadence_id, chore_id FROM work_item_runs")).one()
        link = conn.execute(sa.text("SELECT routine_id, linked_at FROM routine_scopes")).one()
    assert tuple(run) == ("wi_1", None, None)
    assert tuple(link) == ("rtn_1", None)


def test_a_rerun_over_a_store_already_reshaped_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    schema = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == schema


def test_the_downgrade_restores_the_parent_store_and_the_upgrade_runs_again(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    before = _snapshot(engine)
    runner.upgrade(_REVISION)
    after = _snapshot(engine)

    runner.downgrade(_PARENT)

    assert runner.current_revision() == _PARENT
    assert _snapshot(engine) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM work_item_runs")).scalar() == 1
        assert conn.execute(sa.text("SELECT COUNT(*) FROM routine_scopes")).scalar() == 1
    runner.upgrade(_REVISION)
    assert runner.current_revision() == _REVISION
    assert _snapshot(engine) == after
