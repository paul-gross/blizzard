"""The actors-by-id revision: in every column naming who acted, a username becomes its user's id, while NULL, an id, an
unknown name, a hub word, and — in a runner column — a host of the row's tenant stay; a re-run changes nothing; the
downgrade restores usernames except where the upgrade would have kept the name, touching no other column; and a run in
either direction stopped after any batch reruns to the unbroken end."""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import islice

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub

pytestmark = pytest.mark.component

_PARENT = "20261215_1000_runner_requeue_notes"
_REVISION = "20261223_0900_actors_by_id"
_MODULE = importlib.import_module(f"winter_fleet.hub.store.migrations.versions.{_REVISION}")
_AT = datetime(2026, 12, 1, tzinfo=UTC)
_OTHER = "ten_other"

#: username → user id. ``box1`` names a host of the seeded tenant, ``box2`` only one of the other tenant.
_USERS = {"alice": "usr_a", "operator": "usr_op", "box1": "usr_box", "box2": "usr_box2"}
#: Every actor value seeded into every listed column: usernames, a hub word, a stranger, and ids.
_VALUES: tuple[str | None, ...] = ("alice", "operator", "box1", "box2", "ghost", "usr_a", "usr_op", "usr_box", None)
_NULLABLE = {
    ("chunk_stopped", "stopped_by"),
    ("chunk_dependencies", "released_by"),
    ("requeues", "requeued_by"),
    ("hosts", "added_by"),
    ("runner_registrations", "added_by"),
}
_RUNNER_TABLES = {
    "runner_registrations",
    "runner_pause_facts",
    "runner_lifecycle_facts",
    "runner_token_revocations",
    "runner_local_pause_facts",
}
_LISTED = [(table, column) for table, column, _ in _MODULE._COLUMNS]

Key = tuple[str, str, tuple[object, ...]]


def _upgraded(table: str, value: str | None) -> str | None:
    if value in ("alice", "box2") or (value == "box1" and table not in _RUNNER_TABLES):
        return _USERS[value]
    return value


def _downgraded(table: str, value: str | None) -> str | None:
    if value in ("usr_a", "usr_box2") or (value == "usr_box" and table not in _RUNNER_TABLES):
        return {v: k for k, v in _USERS.items()}[value]
    return value


def _tables(conn: sa.Connection) -> dict[str, sa.Table]:
    metadata = sa.MetaData()
    metadata.reflect(conn)
    return dict(metadata.tables)


def _seed(engine: sa.Engine) -> dict[Key, str | None]:
    """Parent rows, users, hosts, and one row per seeded value in each listed column; returns each row's value."""
    seeded: dict[Key, str | None] = {}
    with engine.begin() as conn:
        t = _tables(conn)
        tenant, project = conn.execute(sa.text("SELECT tenant_id, project_id FROM projects")).one()

        def add(table: str, **values: object) -> tuple[object, ...]:
            row = {"tenant_id": tenant, **values}
            return tuple(conn.execute(t[table].insert().values(row)).inserted_primary_key or ())

        conn.execute(t["tenants"].insert().values(tenant_id=_OTHER, name="other", created_at=_AT, created_by="hub"))
        for username, user_id in _USERS.items():
            conn.execute(
                t["users"].insert().values(id=user_id, username=username, display_name=username, created_at=_AT)
            )
        add("hosts", host_id="hst_box1", name="box1", added_at=_AT, added_by=None)
        add("hosts", host_id="hst_box2", name="box2", added_at=_AT, added_by=None, tenant_id=_OTHER)
        add("graphs", graph_id="gr_1", name="g", entry_node_id="nd_1", definition_yaml="", created_at=_AT)
        for chunk in ("ch_1", "ch_2"):
            add("chunks", chunk_id=chunk, graph_id="gr_1", minted_at=_AT, project_id=project)
        add("runner_registrations", runner_id="rn_parent", name="parent", added_at=_AT, added_by=None)
        add("scopes", scope_id="sc_1", slug="s", description="", created_at=_AT, project_id=project)
        add(
            "routines",
            routine_id="rt_1",
            name="r",
            graph_name="g",
            default_scope_id="sc_1",
            created_at=_AT,
            project_id=project,
            slug="r",
        )
        add("cadences", cadence_id="cd_1", slug="c", name="c", created_at=_AT, project_id=project)
        add("membership_facts", user_id="usr_a", set_at=_AT, set_by="usr_a")
        add("membership_facts", user_id="usr_a", set_at=_AT, set_by="alice")

        def one(value: str | None, table: str, column: str, **values: object) -> None:
            if value is None and (table, column) not in _NULLABLE:
                return
            seeded[(table, column, add(table, **{column: value}, **values))] = value

        for i, value in enumerate(_VALUES):
            one(value, "chunk_stopped", "stopped_by", chunk_id="ch_1", stopped_at=_AT)
            one(value, "chunk_completed", "completed_by", chunk_id="ch_1", completed_at=_AT)
            one(value, "chunk_deleted", "deleted_by", chunk_id="ch_1", deleted_at=_AT)
            declared = value if value is not None else "ghost"
            pk = add(
                "chunk_dependencies",
                dependency_id=f"dep_{i}",
                dependent_chunk_id="ch_1",
                prerequisite_chunk_id="ch_2",
                declared_at=_AT,
                declared_by=declared,
                released_by=value,
            )
            seeded[("chunk_dependencies", "declared_by", pk)] = declared
            seeded[("chunk_dependencies", "released_by", pk)] = value
            one(value, "requeues", "requeued_by", chunk_id="ch_1", requeued_at=_AT)
            one(
                value,
                "chunk_restarts",
                "restarted_by",
                chunk_id="ch_1",
                graph_id="gr_1",
                to_node_id="nd_1",
                epoch=0,
                recorded_at=_AT,
            )
            one(value, "chunk_pause_facts", "set_by", chunk_id="ch_1", paused=True, set_at=_AT)
            one(value, "hosts", "added_by", host_id=f"hst_{i}", name=f"h{i}", added_at=_AT)
            one(value, "host_lifecycle_facts", "set_by", host_id="hst_box1", retired=False, set_at=_AT)
            one(value, "host_token_revocations", "revoked_by", host_id="hst_box1", token_hash="x", revoked_at=_AT)
            one(value, "runner_registrations", "added_by", runner_id=f"rn_{i}", name=f"r{i}", added_at=_AT)
            one(value, "runner_pause_facts", "set_by", runner_id="rn_parent", paused=True, set_at=_AT)
            one(value, "runner_lifecycle_facts", "set_by", runner_id="rn_parent", retired=False, set_at=_AT)
            one(value, "runner_token_revocations", "revoked_by", runner_id="rn_parent", token_hash="x", revoked_at=_AT)
            one(value, "runner_local_pause_facts", "set_by", runner_id="rn_parent", paused=True, set_at=_AT)
            one(value, "routine_lifecycle_facts", "set_by", routine_id="rt_1", retired=False, set_at=_AT)
            one(value, "cadence_lifecycle_facts", "set_by", cadence_id="cd_1", retired=False, set_at=_AT)
            one(value, "scope_lifecycle_facts", "set_by", scope_id="sc_1", retired=False, set_at=_AT)
            if value is not None:
                add(
                    "questions",
                    question_id=f"q_{i}",
                    chunk_id="ch_1",
                    runner_id="rn_parent",
                    epoch=0,
                    question="?",
                    options="[]",
                    asked_at=_AT,
                    project_id=project,
                )
                one(value, "question_answers", "answered_by", question_id=f"q_{i}", answer="a", answered_at=_AT)
                add(
                    "decisions",
                    decision_id=f"dc_{i}",
                    chunk_id="ch_1",
                    node_id="nd_1",
                    node_name="n",
                    epoch=0,
                    choices="[]",
                    submitted_at=_AT,
                    project_id=project,
                )
                one(value, "decision_resolutions", "resolved_by", decision_id=f"dc_{i}", choice="c", resolved_at=_AT)
    assert {(table, column) for table, column, _ in seeded} == set(_LISTED)
    return seeded


def _pk_columns(table: str) -> tuple[str, ...]:
    return next(pk for name, _, pk in _MODULE._COLUMNS if name == table)


def _state(engine: sa.Engine, keys: Iterator[Key] | dict[Key, str | None]) -> dict[Key, str | None]:
    with engine.connect() as conn:
        t = _tables(conn)
        state: dict[Key, str | None] = {}
        for table, column, pk in keys:
            where = [t[table].c[name] == value for name, value in zip(_pk_columns(table), pk, strict=True)]
            state[(table, column, pk)] = conn.execute(sa.select(t[table].c[column]).where(*where)).scalar_one()
        return state


def _others(engine: sa.Engine) -> dict[str, list[tuple[object, ...]]]:
    """Columns outside the listed ones that hold a person or a name: they must never change."""
    with engine.connect() as conn:
        return {
            "membership_facts": [
                tuple(r) for r in conn.execute(sa.text("SELECT id, set_by FROM membership_facts ORDER BY id"))
            ],
            "users": [tuple(r) for r in conn.execute(sa.text("SELECT id, username FROM users ORDER BY id"))],
            "hosts": [tuple(r) for r in conn.execute(sa.text("SELECT host_id, name FROM hosts ORDER BY host_id"))],
        }


def _restamp(engine: sa.Engine, revision: str = _PARENT) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(f"UPDATE alembic_version SET version_num = '{revision}'"))


def _reset(engine: sa.Engine, values: dict[Key, str | None]) -> None:
    """Write each listed actor cell back to ``values``."""
    with engine.begin() as conn:
        t = _tables(conn)
        for (table, column, pk), value in values.items():
            where = [t[table].c[name] == key for name, key in zip(_pk_columns(table), pk, strict=True)]
            conn.execute(t[table].update().where(*where).values({column: value}))


def _stop_after(engine: sa.Engine, batches: int, *, to_ids: bool) -> None:
    """Run ``batches`` one-row batches of the conversion, committing each, then stop."""
    with engine.connect() as conn:
        steps = _MODULE._steps(conn, to_ids=to_ids)
        for changed in islice(steps, batches):
            assert changed == 1
            conn.commit()
        steps.close()


def test_the_upgrade_turns_each_actor_username_into_its_user_id_and_leaves_every_other_value(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    others = _others(engine)

    runner.upgrade(_REVISION)

    assert _state(engine, seeded) == {(t, c, pk): _upgraded(t, v) for (t, c, pk), v in seeded.items()}
    assert _others(engine) == others
    assert ("membership_facts", "set_by") not in _LISTED


def test_a_rerun_over_a_converted_store_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    runner.upgrade(_REVISION)
    converted = _state(engine, seeded)
    _restamp(engine)

    runner.upgrade(_REVISION)

    assert _state(engine, seeded) == converted


def test_the_downgrade_restores_usernames_but_keeps_ids_the_upgrade_would_not_have_made(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    others = _others(engine)
    runner.upgrade(_REVISION)

    runner.downgrade(_PARENT)

    restored = _state(engine, seeded)
    assert restored == {(t, c, pk): _downgraded(t, _upgraded(t, v)) for (t, c, pk), v in seeded.items()}
    assert "usr_a" not in restored.values()
    assert {v for (t, _, _), v in restored.items() if t in _RUNNER_TABLES} >= {"usr_op", "usr_box", "box1", "operator"}
    assert {v for (t, _, _), v in restored.items() if t not in _RUNNER_TABLES} >= {"usr_op", "box1", "box2"}
    assert _others(engine) == others


def test_upgrade_downgrade_upgrade_keeps_every_act_with_its_person(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    runner.upgrade(_REVISION)
    first = _state(engine, seeded)

    runner.downgrade(_PARENT)
    runner.upgrade(_REVISION)

    assert _state(engine, seeded) == first
    assert {v for (t, _, _), v in first.items() if t in _RUNNER_TABLES} >= {"usr_op", "usr_box", "usr_box2"}


def test_a_run_stopped_after_any_batch_reruns_to_the_unbroken_end(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    unbroken = {(t, c, pk): _upgraded(t, v) for (t, c, pk), v in seeded.items()}
    converted = sum(unbroken[key] != value for key, value in seeded.items())
    monkeypatch.setattr(_MODULE, "_BATCH", 1)

    for stopped_after in range(converted + 1):
        _reset(engine, seeded)
        _restamp(engine)
        _stop_after(engine, stopped_after, to_ids=True)

        runner.upgrade(_REVISION)

        assert _state(engine, seeded) == unbroken, stopped_after
    with engine.connect() as conn:
        assert sum(_MODULE._steps(conn, to_ids=True)) == 0


def test_a_downgrade_stopped_after_any_batch_reruns_to_the_unbroken_end(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    seeded = _seed(engine)
    runner.upgrade(_REVISION)
    upgraded = _state(engine, seeded)
    unbroken = {(t, c, pk): _downgraded(t, v) for (t, c, pk), v in upgraded.items()}
    restored = sum(unbroken[key] != value for key, value in upgraded.items())
    assert restored > 0
    monkeypatch.setattr(_MODULE, "_BATCH", 1)

    for stopped_after in range(restored + 1):
        _reset(engine, upgraded)
        _restamp(engine, _REVISION)
        _stop_after(engine, stopped_after, to_ids=False)

        runner.downgrade(_PARENT)

        assert _state(engine, seeded) == unbroken, stopped_after
    with engine.connect() as conn:
        assert sum(_MODULE._steps(conn, to_ids=False)) == 0
