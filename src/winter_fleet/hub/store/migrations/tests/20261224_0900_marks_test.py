"""The marks revision: existing rows come through unmarked, a re-run changes nothing, and the downgrade restores the
parent store, marked rows kept without their marks."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot

pytestmark = [pytest.mark.component]

_PARENT = "20261223_0900_actors_by_id"
_REVISION = "20261224_0900_marks"
_TENANT = "ten_marks"
_MARKED = ("graphs", "graph_nodes", "hosts", "runner_registrations")


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _seed(engine: sa.Engine) -> None:
    insert(engine, "tenants", [{"tenant_id": _TENANT, "name": "marks"}])
    insert(engine, "graphs", [{"tenant_id": _TENANT, "graph_id": "gr_a"}])
    insert(engine, "graph_nodes", [{"tenant_id": _TENANT, "graph_id": "gr_a", "node_id": "nd_a"}])
    insert(engine, "hosts", [{"tenant_id": _TENANT, "host_id": "host_a"}])
    insert(engine, "runner_registrations", [{"tenant_id": _TENANT, "runner_id": "run_a"}])


def test_every_row_already_held_comes_through_unmarked(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)

    for table in _MARKED:
        marks = query(engine, f"SELECT emoji, icon_digest FROM {table} WHERE tenant_id = :t", t=_TENANT)
        assert marks == [(None, None)], table


def test_two_tenants_hold_one_digest_and_one_tenant_holds_it_once(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub(_REVISION)
    icon = {"digest": "d1", "media_type": "image/png", "data": b"x"}
    insert(engine, "tenants", [{"tenant_id": "ten_a", "name": "a"}, {"tenant_id": "ten_b", "name": "b"}])

    insert(engine, "mark_icons", [{"tenant_id": "ten_a", **icon}, {"tenant_id": "ten_b", **icon}])

    with pytest.raises(IntegrityError):
        insert(engine, "mark_icons", [{"tenant_id": "ten_a", **icon}])


def test_a_rerun_over_a_store_already_reshaped_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    schema = _snapshot(engine)
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{_PARENT}'"))

    runner.upgrade(_REVISION)

    assert _snapshot(engine) == schema


def test_the_downgrade_restores_the_store_and_keeps_marked_rows(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = _snapshot(engine)
    _seed(engine)
    runner.upgrade(_REVISION)
    with engine.begin() as conn:
        for table in _MARKED:
            conn.execute(sa.text(f"UPDATE {table} SET emoji = '🐢'"))

    runner.downgrade(_PARENT)

    assert _snapshot(engine) == before
    for table in _MARKED:
        assert query(engine, f"SELECT count(*) FROM {table} WHERE tenant_id = :t", t=_TENANT) == [(1,)], table
    runner.upgrade(_REVISION)
    assert sa.inspect(engine).has_table("mark_icons")
