"""The roles-and-grants revision: every tenant gains the built-in roles and their verbs, each membership in force a
grant of the same role across the tenant with its ``set_at`` and ``set_by``, and each invitation its role's id; a
rerun changes nothing; the downgrade drops only what the upgrade added; a run in either direction stopped after any
table change or batch reruns to the unbroken end; and every narrowed read has an index to use."""

from __future__ import annotations

import importlib
from collections.abc import Generator
from datetime import UTC, datetime
from itertools import islice
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from tests.support.migrations.store_backends import MigratedHub
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.narrowing import UNINDEXED_REACH, linked_through
from winter_fleet.hub.store.scoped import is_tenant_owned
from winter_fleet.hub.store.table_reach import Parent, reach_of
from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION

pytestmark = pytest.mark.component

_PARENT = "20261224_0900_marks"
_REVISION = "20261224_0900_roles_and_grants"
_MODULE = importlib.import_module(f"winter_fleet.hub.store.migrations.versions.{_REVISION}")
_AT = datetime(2026, 12, 1, tzinfo=UTC)
_OTHER = "ten_other"
#: The verbs each built-in role is seeded with, as the bundles stood when the revision was written.
_VERBS: dict[str, set[str]] = {
    "guest": {"fleet:view"},
    "contributor": {
        "fleet:view",
        "chunk:ingest",
        "chunk:control",
        "question:answer",
        "gate:resolve",
        "queue:reorder",
        "transcript:read",
        "garden:triage",
    },
    "admin": set(),
}
_ADDED_TABLES = ("roles", "role_verbs", "grant_facts")
_ADDED_INDEXES = {
    "project_former_slugs": {"ix_project_former_slugs_tenant_project"},
    "work_items": {"ix_work_items_tenant_project"},
    "work_item_runs": {"ix_work_item_runs_tenant_project"},
}


def _at(minute: int) -> datetime:
    return _AT.replace(minute=minute)


def _seed(engine: sa.Engine) -> str:
    """Two tenants, their people's membership histories, and an invitation of each role; returns the first tenant."""
    with engine.begin() as conn:
        tenant = conn.execute(sa.text("SELECT tenant_id FROM tenants")).scalar_one()
        conn.execute(
            sa.text("INSERT INTO tenants (tenant_id, name, created_at, created_by) VALUES (:t, 'other', :at, 'hub')"),
            {"t": _OTHER, "at": _AT},
        )
        for user in ("usr_a", "usr_b", "usr_c", "usr_d"):
            conn.execute(
                sa.text("INSERT INTO users (id, username, display_name, created_at) VALUES (:id, :id, :id, :at)"),
                {"id": user, "at": _AT},
            )
        memberships = [
            (tenant, "usr_a", "admin", 1, "bootstrap"),
            (tenant, "usr_b", "guest", 2, "usr_a"),
            (tenant, "usr_b", "contributor", 3, "usr_a"),
            (tenant, "usr_c", "contributor", 4, "usr_a"),
            (tenant, "usr_c", None, 5, "usr_a"),
            (_OTHER, "usr_a", "guest", 6, "inv_x"),
            (_OTHER, "usr_d", "admin", 7, "operator"),
        ]
        for tenant_id, user, role, minute, by in memberships:
            conn.execute(
                sa.text(
                    "INSERT INTO membership_facts (tenant_id, user_id, role, set_at, set_by)"
                    " VALUES (:t, :u, :r, :at, :by)"
                ),
                {"t": tenant_id, "u": user, "r": role, "at": _at(minute), "by": by},
            )
        for i, (tenant_id, role) in enumerate(
            [(tenant, "guest"), (tenant, "contributor"), (_OTHER, "admin"), (_OTHER, "contributor")]
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO invitations (invitation_id, tenant_id, email, role, token_hash, created_by,"
                    " created_at, expires_at) VALUES (:id, :t, :e, :r, :h, 'usr_a', :at, :at)"
                ),
                {"id": f"inv_{i}", "t": tenant_id, "e": f"p{i}@example.com", "r": role, "h": f"h{i}", "at": _AT},
            )
    return tenant


def _rows(conn: sa.Connection, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(sa.text(sql))]


#: The tables whose columns or indexes the revision changes; the stopped-run loops inspect only these.
_TOUCHED = frozenset({*_ADDED_TABLES, *_ADDED_INDEXES, "invitations"})


def _shape(engine: sa.Engine, *, touched_only: bool = False) -> dict[str, Any]:
    """Every table's name, with its columns and index names, or with them only for :data:`_TOUCHED` tables."""
    inspector = sa.inspect(engine)
    return {
        table: (
            sorted(str(c["name"]) for c in inspector.get_columns(table)),
            sorted(str(i["name"]) for i in inspector.get_indexes(table)),
        )
        if not touched_only or table in _TOUCHED
        else None
        for table in sorted(inspector.get_table_names())
    }


def _state(engine: sa.Engine, *, touched_only: bool = False) -> dict[str, Any]:
    """The schema and every row this revision writes or reads."""
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.connect() as conn:
        state: dict[str, Any] = {
            "shape": _shape(engine, touched_only=touched_only),
            "membership_facts": _rows(
                conn, "SELECT id, tenant_id, user_id, role, set_at, set_by FROM membership_facts ORDER BY id"
            ),
        }
        invitation_columns = {str(c["name"]) for c in inspector.get_columns("invitations")}
        extra = [c for c in ("role_id", "project_id") if c in invitation_columns]
        state["invitations"] = _rows(
            conn,
            f"SELECT {', '.join(['invitation_id', 'tenant_id', 'role', *extra])} FROM invitations ORDER BY invitation_id",
        )
        if "roles" in tables:
            state["roles"] = _rows(
                conn,
                "SELECT role_id, tenant_id, name, builtin, revision, created_at, removed_at FROM roles ORDER BY role_id",
            )
        if "role_verbs" in tables:
            state["role_verbs"] = _rows(conn, "SELECT role_id, verb, tenant_id FROM role_verbs ORDER BY role_id, verb")
        if "grant_facts" in tables:
            state["grant_facts"] = _rows(
                conn,
                "SELECT id, tenant_id, holder_kind, holder_id, project_id, role_id, set_at, set_by"
                " FROM grant_facts ORDER BY id",
            )
    return state


def _restamp(engine: sa.Engine, revision: str) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{revision}'"))


def _stop_after(engine: sa.Engine, steps: int, *, up: bool) -> int:
    """Run ``steps`` steps of the revision in one direction, committing each, then stop; returns how many ran."""
    with engine.connect() as conn:
        ops = Operations(MigrationContext.configure(conn))
        run: Generator[str] = _MODULE._up(ops) if up else _MODULE._down(ops)
        ran = 0
        for _ in islice(run, steps):
            conn.commit()
            ran += 1
        conn.commit()
        run.close()
    return ran


def _role_id(conn: sa.Connection, tenant: str, builtin: str) -> str:
    return conn.execute(
        sa.text("SELECT role_id FROM roles WHERE tenant_id = :t AND builtin = :b"), {"t": tenant, "b": builtin}
    ).scalar_one()


def test_the_upgrade_seeds_every_tenants_roles_and_carries_each_membership_in_force(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = _seed(engine)

    runner.upgrade(_REVISION)

    with engine.connect() as conn:
        for each in (tenant, _OTHER):
            roles = _rows(conn, f"SELECT name, builtin, revision, removed_at FROM roles WHERE tenant_id = '{each}'")
            assert sorted(roles) == [
                ("admin", "admin", 1, None),
                ("contributor", "contributor", 1, None),
                ("guest", "guest", 1, None),
            ]
            for role, verbs in _VERBS.items():
                held = _rows(
                    conn,
                    "SELECT v.verb FROM role_verbs v JOIN roles r ON r.role_id = v.role_id"
                    f" WHERE r.tenant_id = '{each}' AND r.builtin = '{role}' AND v.tenant_id = '{each}'",
                )
                assert {verb for (verb,) in held} == verbs, role
        g = schema.grant_facts.c
        grants = [
            tuple(row)
            for row in conn.execution_options(**{HUB_SCOPED_OPTION: True}).execute(
                sa.select(
                    g.tenant_id, g.holder_kind, g.holder_id, g.project_id, g.role_id, g.set_at, g.set_by
                ).order_by(g.id)
            )
        ]
        assert grants == [
            (tenant, "user", "usr_a", None, _role_id(conn, tenant, "admin"), _at(1), "bootstrap"),
            (tenant, "user", "usr_b", None, _role_id(conn, tenant, "contributor"), _at(3), "usr_a"),
            (_OTHER, "user", "usr_a", None, _role_id(conn, _OTHER, "guest"), _at(6), "inv_x"),
            (_OTHER, "user", "usr_d", None, _role_id(conn, _OTHER, "admin"), _at(7), "operator"),
        ]
        invitations = _rows(
            conn, "SELECT invitation_id, tenant_id, role, role_id, project_id FROM invitations ORDER BY invitation_id"
        )
        assert invitations == [(inv, t, role, _role_id(conn, t, role), None) for inv, t, role, _, _ in invitations]
        assert len(invitations) == 4


def test_a_rerun_over_an_upgraded_store_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    runner.upgrade(_REVISION)
    upgraded = _state(engine)
    _restamp(engine, _PARENT)

    runner.upgrade(_REVISION)

    assert _state(engine) == upgraded


def test_the_downgrade_drops_only_what_the_upgrade_added(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    before = _state(engine)
    runner.upgrade(_REVISION)
    upgraded = _shape(engine)
    for table in _ADDED_TABLES:
        assert table in upgraded
    for table, names in _ADDED_INDEXES.items():
        assert names <= set(upgraded[table][1])
    assert {"role_id", "project_id"} <= set(upgraded["invitations"][0])

    runner.downgrade(_PARENT)

    assert _state(engine) == before


def test_an_upgrade_stopped_after_any_step_or_batch_reruns_to_the_unbroken_end(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    monkeypatch.setattr(_MODULE, "_BATCH", 1)
    runner.upgrade(_REVISION)
    unbroken = _state(engine, touched_only=True)
    full = _state(engine)
    runner.downgrade(_PARENT)
    steps = _stop_after(engine, 10_000, up=True)
    assert _state(engine) == full
    assert steps > len(_ADDED_TABLES) + len(_ADDED_INDEXES) + 1, steps
    _restamp(engine, _REVISION)
    runner.downgrade(_PARENT)

    for stopped_after in range(steps + 1):
        assert _stop_after(engine, stopped_after, up=True) == stopped_after
        runner.upgrade(_REVISION)

        assert _state(engine, touched_only=True) == unbroken, stopped_after
        runner.downgrade(_PARENT)


def test_a_downgrade_stopped_after_any_step_reruns_to_the_unbroken_end(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    before = _state(engine)
    touched_before = _state(engine, touched_only=True)
    runner.upgrade(_REVISION)
    steps = _stop_after(engine, 10_000, up=False)
    assert _state(engine) == before
    _restamp(engine, _PARENT)
    runner.upgrade(_REVISION)

    for stopped_after in range(steps + 1):
        assert _stop_after(engine, stopped_after, up=False) == stopped_after
        runner.downgrade(_PARENT)

        assert _state(engine, touched_only=True) == touched_before, stopped_after
        runner.upgrade(_REVISION)


def test_a_downgrade_rerun_after_a_batch_copy_left_behind_replaces_it(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    before = _state(engine)
    runner.upgrade(_REVISION)
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE _alembic_tmp_invitations (invitation_id VARCHAR)"))

    runner.downgrade(_PARENT)

    assert _state(engine) == before


def _leads(keys: list[list[str]], column: str) -> bool:
    return any(key[:1] == [column] or key[:2] == ["tenant_id", column] for key in keys)


def test_every_narrowed_read_has_an_index_to_use_once_upgraded(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub("head")
    inspector = sa.inspect(engine)
    keys: dict[str, list[list[str]]] = {}

    def keys_of(table: str) -> list[list[str]]:
        if table not in keys:
            found = [list(inspector.get_pk_constraint(table)["constrained_columns"])]
            found += [list(u["column_names"]) for u in inspector.get_unique_constraints(table)]
            found += [[str(c) for c in i["column_names"]] for i in inspector.get_indexes(table)]
            keys[table] = found
        return keys[table]

    def indexed(table: sa.Table) -> bool:
        match reach_of(table):
            case "project":
                return _leads(keys_of(table.name), "project_id")
            case "chunk":
                return _leads(keys_of("chunks"), "chunk_id")
            case Parent() as parent:
                return _leads(keys_of(parent.table.name), parent.parent_key(table))
            case tuple() as parents:
                return all(_leads(keys_of(p.table.name), p.parent_key(table)) for p in parents)
            case "linked":
                column, links, facts = linked_through(table)
                return _leads(keys_of(links.name), column) and _leads(keys_of(facts.name), "project_id")
            case _:
                return True

    unindexed = [t.name for t in schema.metadata.sorted_tables if is_tenant_owned(t) and not indexed(t)]

    assert unindexed == []
    assert UNINDEXED_REACH == {}
