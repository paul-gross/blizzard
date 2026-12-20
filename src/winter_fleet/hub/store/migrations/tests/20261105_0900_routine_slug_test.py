"""The slug revision fills each routine's slug from its name, leaves lineage rows alone, and walks back."""

from __future__ import annotations

from datetime import datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub

pytestmark = pytest.mark.component

_PARENT = "20261104_0900_drop_graph_nodes_run"
_REVISION = "20261105_0900_routine_slug"
_NAMES = ("Arch Sweep", "docs-sweep")


def _seed(engine: sa.Engine) -> None:
    insert(engine, "tenants", [{"tenant_id": "tenant_1", "name": "tenant_1"}])
    insert(engine, "projects", [{"project_id": "prj_1", "tenant_id": "tenant_1", "slug": "p", "name": "p"}])
    insert(engine, "scopes", [{"scope_id": "sc_1", "tenant_id": "tenant_1", "project_id": "prj_1", "slug": "core"}])
    insert(engine, "graphs", [{"graph_id": "gr_1", "tenant_id": "tenant_1"}])
    insert(engine, "chunks", [{"chunk_id": "ch_1", "graph_id": "gr_1", "tenant_id": "tenant_1", "project_id": "prj_1"}])
    for index, name in enumerate(_NAMES):
        common = {"tenant_id": "tenant_1", "project_id": "prj_1"}
        insert(
            engine,
            "routines",
            [
                {
                    **common,
                    "routine_id": f"rtn_{index}",
                    "name": name,
                    "default_scope_id": "sc_1",
                    "graph_name": "g",
                    "created_at": datetime(2026, 11, 1),
                    "revision": 1,
                }
            ],
        )
        insert(
            engine,
            "findings",
            [
                {
                    **common,
                    "finding_id": f"fin_{index}",
                    "routine_name": name,
                    "scope_id": "sc_1",
                    "scope_slug": "core",
                    "class": "c",
                    "locus": "a.py",
                    "summary": "s",
                    "source": "routine",
                }
            ],
        )
        insert(
            engine,
            "artifacts",
            [{"artifact_id": f"fins_{index}", "chunk_id": "ch_1", "tenant_id": "tenant_1", "seq": index}],
        )
        insert(
            engine,
            "finding_sets",
            [
                {
                    **common,
                    "finding_set_id": f"fins_{index}",
                    "artifact_id": f"fins_{index}",
                    "chunk_id": "ch_1",
                    "scope_id": "sc_1",
                    "scope_slug": "core",
                    "routine_name": name,
                    "revisions": "{}",
                }
            ],
        )
        insert(engine, "work_items", [{**common, "work_item_id": f"wi_{index}", "ref": f"ref_{index}"}])
        insert(
            engine,
            "work_item_runs",
            [{**common, "work_item_id": f"wi_{index}", "routine_name": name, "scope_id": "sc_1", "mode": "full"}],
        )


def _slugs(engine: sa.Engine) -> dict[str, str]:
    with engine.connect() as conn:
        return {str(r.name): str(r.slug) for r in conn.execute(sa.text("SELECT name, slug FROM routines"))}


_LINEAGE_TABLES = ("findings", "finding_sets", "work_item_runs")


def _lineage(engine: sa.Engine) -> dict[str, list[str]]:
    with engine.connect() as conn:
        return {
            table: sorted(conn.execute(sa.text(f"SELECT routine_name FROM {table}")).scalars())
            for table in _LINEAGE_TABLES
        }


def test_upgrade_fills_slug_from_name_and_round_trips(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)
    inspector = sa.inspect(engine)
    assert _slugs(engine) == {name: name for name in _NAMES}
    assert _lineage(engine) == {table: sorted(_NAMES) for table in _LINEAGE_TABLES}
    assert {u["name"] for u in inspector.get_unique_constraints("routines")} == {"uq_routines_project_slug"}
    assert {
        i["name"]: i["column_names"] for i in inspector.get_indexes("routines") if not i.get("duplicates_constraint")
    } == {"ix_routines_tenant_slug": ["tenant_id", "slug"]}
    slug = next(c for c in inspector.get_columns("routines") if c["name"] == "slug")
    assert not slug["nullable"]

    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE routines SET name = 'Edited' WHERE slug = 'docs-sweep'"))
    runner.downgrade(_PARENT)
    inspector = sa.inspect(engine)
    assert "slug" not in {c["name"] for c in inspector.get_columns("routines")}
    assert {u["name"] for u in inspector.get_unique_constraints("routines")} == {"uq_routines_project_name"}
    assert {i["name"] for i in inspector.get_indexes("routines") if not i.get("duplicates_constraint")} == {
        "ix_routines_tenant_name"
    }
    with engine.connect() as conn:
        names = sorted(conn.execute(sa.text("SELECT name FROM routines")).scalars())
    assert names == sorted(_NAMES)

    runner.upgrade(_REVISION)
    assert _slugs(engine) == {name: name for name in _NAMES}
