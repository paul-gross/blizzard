"""The step-starts revision: the table and its live-row index appear, and each chunk not done, stopped, or deleted
gains a live row when it stands at a runner node under a live route, or at a hub node that has had a turn since it
arrived and since its route was last released — none at a gate, unclaimed, or waiting with no turn; the row is
entered by the newest movement, or by the claim when that came later; a rerun changes nothing; the downgrade drops
only what the upgrade added; and a run in either direction stopped after any step or batch reruns to the unbroken
end."""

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
from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION

pytestmark = pytest.mark.component

_PARENT = "20261224_0900_roles_and_grants"
_REVISION = "20261225_0900_step_starts"
_MODULE = importlib.import_module(f"winter_fleet.hub.store.migrations.versions.{_REVISION}")
_AT = datetime(2026, 12, 1, tzinfo=UTC)
_GRAPH = "gr_sst"
_RUN, _GATE, _HUB = "nd_sst_run", "nd_sst_gate", "nd_sst_hub"


def _at(minute: int) -> datetime:
    return _AT.replace(minute=minute)


class _Seeder:
    def __init__(self, conn: sa.Connection, tenant: str, project: str) -> None:
        self.conn, self.tenant, self.project = conn, tenant, project
        self._seq: dict[str, int] = {}

    def _run(self, sql: str, **params: Any) -> None:
        self.conn.execute(sa.text(sql), {"t": self.tenant, **params})

    def _next_seq(self, chunk: str) -> int:
        self._seq[chunk] = self._seq.get(chunk, 0) + 1
        return self._seq[chunk]

    def chunk(self, chunk: str) -> None:
        self._run(
            "INSERT INTO chunks (chunk_id, graph_id, minted_at, tenant_id, project_id) VALUES (:c, :g, :at, :t, :p)",
            c=chunk,
            g=_GRAPH,
            at=_at(0),
            p=self.project,
        )

    def transition(self, chunk: str, to_node: str, minute: int, epoch: int = 1) -> None:
        self._run(
            "INSERT INTO transitions (transition_id, chunk_id, graph_id, to_node_id, epoch, runner_id, recorded_at,"
            " tenant_id) VALUES (:id, :c, :g, :n, :e, 'run_1', :at, :t)",
            id=f"tr_{chunk}_{minute}",
            c=chunk,
            g=_GRAPH,
            n=to_node,
            e=epoch,
            at=_at(minute),
        )

    def restart(self, chunk: str, to_node: str, minute: int, epoch: int) -> None:
        self._run(
            "INSERT INTO chunk_restarts (chunk_id, graph_id, to_node_id, epoch, restarted_by, recorded_at, tenant_id)"
            " VALUES (:c, :g, :n, :e, 'usr_a', :at, :t)",
            c=chunk,
            g=_GRAPH,
            n=to_node,
            e=epoch,
            at=_at(minute),
        )

    def migration(self, chunk: str, minute: int, epoch: int) -> None:
        """A migration onto the same graph landing on its entry node (``landed_node_id`` null)."""
        self._run(
            "INSERT INTO chunk_migrations (migration_id, chunk_id, from_graph_id, to_graph_id, epoch, recorded_at,"
            " tenant_id) VALUES (:id, :c, :g, :g, :e, :at, :t)",
            id=f"mg_{chunk}",
            c=chunk,
            g=_GRAPH,
            e=epoch,
            at=_at(minute),
        )

    def claim(self, chunk: str, minute: int) -> None:
        self._run(
            "INSERT INTO route_created (route_id, chunk_id, runner_id, workspace_id, created_at, seq, tenant_id)"
            " VALUES (:id, :c, 'run_1', 'ws_1', :at, :s, :t)",
            id=f"rt_{chunk}_{minute}",
            c=chunk,
            at=_at(minute),
            s=self._next_seq(chunk),
        )

    def release(self, chunk: str, minute: int) -> None:
        self._run(
            "INSERT INTO route_released (chunk_id, released_at, seq, tenant_id) VALUES (:c, :at, :s, :t)",
            c=chunk,
            at=_at(minute),
            s=self._next_seq(chunk),
        )

    def turn(self, chunk: str, node: str, minute: int, arrival: int) -> None:
        self._run(
            "INSERT INTO flow_submissions (submission_id, chunk_id, node_id, epoch, generation, arrival, submitted_at,"
            " tenant_id) VALUES (:id, :c, :n, 1, :a, :a, :at, :t)",
            id=f"fsub_{chunk}_{minute}",
            c=chunk,
            n=node,
            a=arrival,
            at=_at(minute),
        )
        self._run(
            "INSERT INTO hub_turns (turn_id, submission_id, started_at, ended_at, outcome, tenant_id)"
            " VALUES (:id, :s, :at, :at, 'passed', :t)",
            id=f"htn_{chunk}_{minute}",
            s=f"fsub_{chunk}_{minute}",
            at=_at(minute),
        )

    def ended(self, table: str, chunk: str, minute: int) -> None:
        column, by = {
            "chunk_stopped": ("stopped_at", "stopped_by"),
            "chunk_deleted": ("deleted_at", "deleted_by"),
            "chunk_completed": ("completed_at", "completed_by"),
        }[table]
        self._run(
            f"INSERT INTO {table} (chunk_id, {column}, {by}, tenant_id) VALUES (:c, :at, 'usr_a', :t)",
            c=chunk,
            at=_at(minute),
        )


#: (chunk, node, entered_by, started minute) of each live row the upgrade backfills.
_EXPECTED = [
    ("ch_claim_after", _RUN, "claim:rt_ch_claim_after_5", 5),
    ("ch_entry_claimed", "nd_sst_entry", "claim:rt_ch_entry_claimed_3", 3),
    ("ch_hub_turned", _HUB, "transition:tr_ch_hub_turned_2", 2),
    ("ch_migrated", "nd_sst_entry", "migration:mg_ch_migrated", 6),
    ("ch_restarted", _RUN, "restart:", 7),
    ("ch_runner_live", _RUN, "transition:tr_ch_runner_live_2", 2),
]


def _seed(engine: sa.Engine) -> None:
    """A graph with a runner entry, a runner node, a gate, and a hub node, and a chunk standing in each case."""
    with engine.begin() as conn:
        tenant = conn.execute(sa.text("SELECT tenant_id FROM tenants")).scalar_one()
        project: str = conn.execute(
            sa.text("SELECT project_id FROM projects WHERE tenant_id = :t ORDER BY project_id LIMIT 1"), {"t": tenant}
        ).scalar_one()
        conn.execute(
            sa.text(
                "INSERT INTO graphs (graph_id, name, entry_node_id, definition_yaml, created_at, tenant_id)"
                " VALUES (:g, 'sst', 'nd_sst_entry', 'yaml', :at, :t)"
            ),
            {"g": _GRAPH, "at": _AT, "t": tenant},
        )
        for node, executor, judged_by in (
            ("nd_sst_entry", "runner", "worker"),
            (_RUN, "runner", "worker"),
            (_GATE, "runner", "human"),
            (_HUB, "hub", "worker"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO graph_nodes (graph_id, node_id, name, executor, session, judged_by, tenant_id)"
                    " VALUES (:g, :n, :n, :x, 'fresh', :j, :t)"
                ),
                {"g": _GRAPH, "n": node, "x": executor, "j": judged_by, "t": tenant},
            )
        seed = _Seeder(conn, tenant, project)
        for chunk in (
            "ch_runner_live",
            "ch_claim_after",
            "ch_released",
            "ch_ready",
            "ch_entry_claimed",
            "ch_gate",
            "ch_hub_waiting",
            "ch_hub_turned",
            "ch_hub_detached",
            "ch_restarted",
            "ch_migrated",
            "ch_done",
            "ch_stopped",
            "ch_deleted",
            "ch_completed",
        ):
            seed.chunk(chunk)
        seed.claim("ch_runner_live", 1)
        seed.transition("ch_runner_live", _RUN, 2)
        seed.transition("ch_claim_after", _RUN, 2)
        seed.claim("ch_claim_after", 5)
        seed.transition("ch_released", _RUN, 2)
        seed.claim("ch_released", 3)
        seed.release("ch_released", 4)
        seed.claim("ch_entry_claimed", 3)
        seed.transition("ch_gate", _GATE, 2)
        seed.claim("ch_gate", 3)
        seed.transition("ch_hub_waiting", _HUB, 2)
        seed.transition("ch_hub_turned", _HUB, 2)
        seed.turn("ch_hub_turned", _HUB, 3, arrival=1)
        seed.transition("ch_hub_detached", _HUB, 2)
        seed.claim("ch_hub_detached", 2)
        seed.turn("ch_hub_detached", _HUB, 3, arrival=2)
        seed.release("ch_hub_detached", 4)
        seed.transition("ch_restarted", _HUB, 2)
        seed.claim("ch_restarted", 3)
        seed.restart("ch_restarted", _RUN, 7, epoch=2)
        seed.transition("ch_migrated", _HUB, 2)
        seed.claim("ch_migrated", 3)
        seed.migration("ch_migrated", 6, epoch=2)
        seed.transition("ch_done", _RUN, 2)
        seed.claim("ch_done", 3)
        seed.transition("ch_done", "done", 4, epoch=2)
        for table, chunk in (
            ("chunk_stopped", "ch_stopped"),
            ("chunk_deleted", "ch_deleted"),
            ("chunk_completed", "ch_completed"),
        ):
            seed.transition(chunk, _RUN, 2)
            seed.claim(chunk, 3)
            seed.ended(table, chunk, 4)


def _rows(conn: sa.Connection, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(sa.text(sql))]


def _shape(engine: sa.Engine) -> dict[str, Any]:
    inspector = sa.inspect(engine)
    return {
        table: (
            sorted(str(c["name"]) for c in inspector.get_columns(table)),
            sorted(str(i["name"]) for i in inspector.get_indexes(table)),
        )
        for table in sorted(inspector.get_table_names())
    }


def _state(engine: sa.Engine) -> dict[str, Any]:
    """The schema and every step-starts row."""
    state: dict[str, Any] = {"shape": _shape(engine)}
    if sa.inspect(engine).has_table("step_starts"):
        with engine.connect() as conn:
            state["step_starts"] = _rows(
                conn,
                "SELECT start_id, tenant_id, chunk_id, node_id, entered_by, user_id, started_at, ended_at"
                " FROM step_starts ORDER BY start_id",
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


def test_the_upgrade_backfills_a_live_row_for_each_chunk_a_worker_has_taken_at_its_node(
    migrated_hub: MigratedHub,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)

    runner.upgrade(_REVISION)

    t = schema.step_starts.c
    with engine.connect() as conn:
        tenant = conn.execute(sa.text("SELECT tenant_id FROM tenants")).scalar_one()
        restart_id = conn.execute(sa.text("SELECT id FROM chunk_restarts WHERE chunk_id = 'ch_restarted'")).scalar_one()
        rows = [
            tuple(row)
            for row in conn.execution_options(**{HUB_SCOPED_OPTION: True}).execute(
                sa.select(t.start_id, t.tenant_id, t.chunk_id, t.node_id, t.entered_by, t.user_id, t.started_at)
                .where(t.ended_at.is_(None))
                .order_by(t.chunk_id)
            )
        ]
    expected = [
        (
            f"sst_{chunk}",
            tenant,
            chunk,
            node,
            f"restart:{restart_id}" if entered_by == "restart:" else entered_by,
            None,
            _at(minute),
        )
        for chunk, node, entered_by, minute in _EXPECTED
    ]
    assert rows == expected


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
    assert "uq_step_starts_tenant_chunk_live" in upgraded["step_starts"][1]

    runner.downgrade(_PARENT)

    assert _state(engine) == before


def test_an_upgrade_stopped_after_any_step_or_batch_reruns_to_the_unbroken_end(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    monkeypatch.setattr(_MODULE, "_BATCH", 1)
    runner.upgrade(_REVISION)
    unbroken = _state(engine)
    runner.downgrade(_PARENT)
    steps = _stop_after(engine, 10_000, up=True)
    assert _state(engine) == unbroken
    assert steps == 2 + len(_EXPECTED), steps
    _restamp(engine, _REVISION)
    runner.downgrade(_PARENT)

    for stopped_after in range(steps + 1):
        assert _stop_after(engine, stopped_after, up=True) == stopped_after
        runner.upgrade(_REVISION)

        assert _state(engine) == unbroken, stopped_after
        runner.downgrade(_PARENT)


def test_a_downgrade_stopped_after_any_step_reruns_to_the_unbroken_end(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed(engine)
    before = _state(engine)
    runner.upgrade(_REVISION)
    steps = _stop_after(engine, 10_000, up=False)
    assert _state(engine) == before
    assert steps == 2, steps
    _restamp(engine, _PARENT)
    runner.upgrade(_REVISION)

    for stopped_after in range(steps + 1):
        assert _stop_after(engine, stopped_after, up=False) == stopped_after
        runner.downgrade(_PARENT)

        assert _state(engine) == before, stopped_after
        runner.upgrade(_REVISION)
