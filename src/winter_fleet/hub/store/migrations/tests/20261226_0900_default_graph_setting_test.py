"""The default-graph-setting revision: ``tenant_settings`` gains ``default_graph`` as the schema declares it; a tenant
that has ever minted a graph named ``default-delivery`` — retired or not — is set to that name and every other tenant
reads ``default``; no graph is renamed; a rerun changes nothing; and the downgrade restores the parent store exactly,
after which the upgrade runs again."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection, hub_stores
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store import schema as s

pytestmark = [pytest.mark.component]

_PARENT = "20261226_0900_named_leases"
_REVISION = "20261226_0900_default_graph_setting"


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _tenant(engine: sa.Engine, tenant: str, graphs: list[str]) -> None:
    insert(engine, "tenants", [{"tenant_id": tenant, "name": tenant}])
    insert(engine, "urgencies", [{"urgency_id": f"urg_{tenant}", "tenant_id": tenant, "slug": "standard"}])
    insert(
        engine,
        "tenant_settings",
        [{"tenant_id": tenant, "default_urgency_id": f"urg_{tenant}", "revision": 1}],
    )
    insert(
        engine,
        "graphs",
        [{"graph_id": f"gr_{tenant}_{i}", "tenant_id": tenant, "name": name} for i, name in enumerate(graphs)],
    )


def _seed(engine: sa.Engine) -> None:
    _tenant(engine, "tenant_upgraded", ["default-delivery", "default-delivery"])
    _tenant(engine, "tenant_other", ["bas-dwf"])
    _tenant(engine, "tenant_empty", [])


def _settings(engine: sa.Engine) -> dict[str, str]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT tenant_id, default_graph FROM tenant_settings")).all()
    return {row.tenant_id: row.default_graph for row in rows if row.tenant_id.startswith("tenant_")}


def _history(engine: sa.Engine) -> list[tuple[object, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT record_key, tenant_id, actor, door, op, revision, diff FROM config_changes"
                " WHERE record_kind = 'tenant_settings' AND record_key LIKE 'tenant_%' ORDER BY id"
            )
        ).all()
    return [tuple(row) for row in rows]


def _revisions(engine: sa.Engine) -> dict[str, int]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT tenant_id, revision FROM tenant_settings")).all()
    return {row.tenant_id: row.revision for row in rows if row.tenant_id.startswith("tenant_")}


def test_a_kept_name_is_an_edit_of_the_settings_in_their_history(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)

    diff = '[{"field": "default_graph", "old": "default", "new": "default-delivery"}]'
    assert _history(engine) == [("tenant_upgraded", "tenant_upgraded", "migration", "migration", "edit", 2, diff)]
    assert _revisions(engine) == {"tenant_upgraded": 2, "tenant_other": 1, "tenant_empty": 1}


def test_the_upgrade_adds_the_column_as_the_schema_declares(
    migrated_hub: MigratedHub, store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    runner, engine = migrated_hub(_PARENT)
    runner.upgrade(_REVISION)
    with hub_stores(store_backend, tmp_path / "declared", store_selection.postgres_url) as peer:
        _, declared = peer("head")
        s.metadata.drop_all(declared)
        s.metadata.create_all(declared)
        assert _snapshot(engine)["tenant_settings"] == _snapshot(declared)["tenant_settings"]


def test_a_tenant_that_minted_default_delivery_keeps_it_and_every_other_reads_default(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)

    assert _settings(engine) == {
        "tenant_upgraded": "default-delivery",
        "tenant_other": "default",
        "tenant_empty": "default",
    }
    with engine.connect() as conn:
        names = conn.execute(sa.text("SELECT name FROM graphs WHERE tenant_id = 'tenant_upgraded'")).scalars().all()
    assert names == ["default-delivery", "default-delivery"]


def test_a_rerun_over_a_store_already_upgraded_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    runner.upgrade(_REVISION)
    schema, settings, history = _snapshot(engine), _settings(engine), _history(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == schema
    assert _settings(engine) == settings
    assert _history(engine) == history


def test_the_downgrade_restores_the_parent_store_and_the_upgrade_runs_again(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    with engine.connect() as conn:
        counts = (
            conn.execute(sa.text("SELECT COUNT(*) FROM tenant_settings")).scalar(),
            conn.execute(sa.text("SELECT COUNT(*) FROM graphs")).scalar(),
        )
    before = _snapshot(engine)
    runner.upgrade(_REVISION)
    after = _snapshot(engine)

    runner.downgrade(_PARENT)

    assert runner.current_revision() == _PARENT
    assert _snapshot(engine) == before
    with engine.connect() as conn:
        assert (
            conn.execute(sa.text("SELECT COUNT(*) FROM tenant_settings")).scalar(),
            conn.execute(sa.text("SELECT COUNT(*) FROM graphs")).scalar(),
        ) == counts
    runner.upgrade(_REVISION)
    assert _snapshot(engine) == after
    assert _settings(engine)["tenant_upgraded"] == "default-delivery"
