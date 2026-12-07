"""Fact-table ``chunk_id`` indexes, hot-path indexes, and spend range, over a migrated-to-head sqlite-on-disk store.

Pins *which named index* each plan uses (narrower than ``tests/component/test_store_read_index_gate.py``'s scan-avoidance gate):
``ChunkFactsStore.load_facts``/``_route_of_conn`` must plan a tenant-and-chunk search through ``ix_<table>_tenant_chunk_id``,
over the
``20260829_1930_fact_tables_chunk_id_index`` table set plus hot-path reads."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, Row, Select
from sqlalchemy.dialects import sqlite

from blizzard.foundation.clock import FixedClock, SystemClock
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.hub.domain.observability.analytics.operational import OperationalCriteria
from blizzard.hub.domain.projects.model import ProjectId
from blizzard.hub.store import schema as s
from blizzard.hub.store.internal import chunk_record_store
from blizzard.hub.store.internal.analytics_operational_store import (
    duration_window_groups_stmt,
    spend_by_model_stmt,
    spend_by_node_stmt,
)
from blizzard.hub.store.internal.chunk_events_store import (
    bounded_stmt,
    chunk_completed_activity_stmt,
    chunk_deleted_activity_stmt,
    chunk_grouped_stmt,
    chunk_migrations_activity_stmt,
    chunk_minted_stmt,
    chunk_pause_facts_activity_stmt,
    chunk_promoted_stmt,
    chunk_restarts_activity_stmt,
    chunk_stopped_activity_stmt,
    decision_resolutions_activity_stmt,
    decisions_activity_stmt,
    deleted_chunk_ids_stmt,
    escalations_activity_stmt,
    question_answers_activity_stmt,
    questions_activity_stmt,
    requeues_activity_stmt,
    route_created_activity_stmt,
    route_released_activity_stmt,
    transitions_activity_stmt,
)
from blizzard.hub.store.internal.chunk_facts_store import ChunkFactsStore
from blizzard.hub.store.internal.env_timeline_store import EnvTimelineStore
from blizzard.hub.store.internal.transcript_event_store import visible_segment_ids_stmt
from blizzard.hub.store.scoped import ScopedStatements
from blizzard.hub.tenancy import StoreScope, TenantId
from tests.support.chunk_world import transition
from tests.support.scaffolding import (
    capture_statements,
    chunk_stores,
    hub_store_connections,
    migrated_hub_at,
    seed_chunk,
    seed_graph,
)

_NOW = datetime(2026, 8, 29, 12, 0, 0, tzinfo=UTC)

# Mirrors the revision's own table list, minus the tables a later revision drops
# (`delivery_pr_opened`, `delivery_pr_closed`) and the three composite-superseded tables
# (`transitions`, `lease_facts`, `chunk_bounces`) — those get their own exact-name
# assertion below, since a substring match here would also match their new
# `ix_<table>_chunk_id_epoch` composite.
_INDEXED_TABLES = (
    "chunk_migrations",
    "chunk_restarts",
    "escalations",
    "route_created",
    "route_released",
    "route_token_minted",
    "questions",
    "decisions",
    "requeues",
    "chunk_pause_facts",
    "usage_facts",
    "delivery_repo_landed",
    "hub_node_poll",
    "chunk_stopped",
    "chunk_completed",
    "chunk_promoted",
    "delivery_landed",
)

# The three `(chunk_id, epoch)` composites that supersede a
# single-column `ix_<table>_chunk_id` index of the same table.
_CHUNK_ID_EPOCH_COMPOSITE_TABLES = ("transitions", "lease_facts", "chunk_bounces")


def _engine(tmp_path: Path) -> Engine:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        seed_graph(conn, "g1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="g1", at=_NOW)
    return engine


def _plan_uses_index(plan: Sequence[Row[Any]], index_name: str) -> bool:
    """Exact-name match: a substring check on ``ix_foo_chunk_id``
    also matches ``ix_foo_chunk_id_epoch``, so a dropped single-column index's name
    could still "pass" by riding its composite successor's plan text. `\\b` fails to
    end the match inside `_epoch` (`_` is a word character), so this only matches the
    index actually named in the plan."""
    pattern = re.compile(rf"\bUSING (?:COVERING )?INDEX {re.escape(index_name)}\b")
    return any(pattern.search(str(row)) for row in plan)


# One tenant's rows of one chunk — the shape every scoped per-chunk read takes.
_BY_CHUNK = "SELECT * FROM {table} WHERE tenant_id = 'ten_index' AND chunk_id = 'ch_1'"


def _seeks_tenant_and_chunk(plan: Sequence[Row[Any]]) -> bool:
    """The search names both columns: an index searched by ``tenant_id`` alone walks every row of the tenant."""
    return any("(tenant_id=? AND chunk_id=?" in str(row) for row in plan)


def _no_temp_btree_for_order_by(plan: Sequence[Row[Any]]) -> bool:
    """Neither a full nor a partial (``... FOR LAST TERM OF ORDER BY``) sort — sqlite emits
    the latter when an index covers the leading `ORDER BY` term but not a trailing
    tie-break column."""
    return not any("USE TEMP B-TREE FOR" in str(row) and "ORDER BY" in str(row) for row in plan)


# The `(tenant_id, chunk_id, recorded_at)` composites serve the superseded check; being a strict superset of
# `ix_<table>_tenant_chunk_id`, they also take the plain per-chunk read on their table.
_RECORDED_AT_COMPOSITE_TABLES = ("chunk_migrations", "chunk_restarts")


@pytest.mark.parametrize("table", _INDEXED_TABLES)
def test_fact_table_chunk_id_read_plans_as_an_index_search(tmp_path: Path, table: str) -> None:
    engine = _engine(tmp_path)
    with engine.connect() as conn:
        plan = conn.execute(sa.text(f"EXPLAIN QUERY PLAN {_BY_CHUNK.format(table=table)}")).all()
    serving = (
        f"ix_{table}_tenant_chunk_id_recorded_at"
        if table in _RECORDED_AT_COMPOSITE_TABLES
        else f"ix_{table}_tenant_chunk_id"
    )
    assert _plan_uses_index(plan, serving), plan
    assert _seeks_tenant_and_chunk(plan), plan


@pytest.mark.parametrize("table", _CHUNK_ID_EPOCH_COMPOSITE_TABLES)
def test_chunk_id_epoch_composite_tables_plan_through_the_exact_composite(tmp_path: Path, table: str) -> None:
    """No `ix_{table}_tenant_chunk_id`: `ix_{table}_tenant_chunk_id_epoch` is a strict superset that serves a
    tenant-and-chunk equality filter through its leading columns."""
    engine = _engine(tmp_path)
    with engine.connect() as conn:
        plan = conn.execute(sa.text(f"EXPLAIN QUERY PLAN {_BY_CHUNK.format(table=table)}")).all()
    assert not _plan_uses_index(plan, f"ix_{table}_tenant_chunk_id"), plan
    assert _seeks_tenant_and_chunk(plan), plan


def test_load_facts_answered_question_read_plans_as_an_index_search(tmp_path: Path) -> None:
    """`load_facts`'s `answered` read joins on `questions.chunk_id`, so it
    plans against `ix_questions_tenant_chunk_id` rather than an unfiltered join."""
    engine = _engine(tmp_path)
    with engine.connect() as conn:
        plan = conn.execute(
            sa.text(
                "EXPLAIN QUERY PLAN SELECT question_answers.question_id FROM question_answers "
                "JOIN questions ON questions.tenant_id = question_answers.tenant_id "
                "AND questions.question_id = question_answers.question_id "
                "WHERE questions.tenant_id = 'ten_index' AND questions.chunk_id = 'ch_1'"
            )
        ).all()
    assert _plan_uses_index(plan, "ix_questions_tenant_chunk_id"), plan


# --- the hot-path reads named in its acceptance criteria --------------

# (label, sql, index name the read must plan through)
_HOT_PATH_INDEX_SEARCHES = (
    (
        "artifacts by chunk",
        "SELECT * FROM artifacts WHERE tenant_id = 'ten_index' AND chunk_id = 'ch_1'",
        "ix_artifacts_tenant_chunk_id_node_id_epoch",
    ),
    (
        "graph_choices by node",
        "SELECT * FROM graph_choices WHERE tenant_id = 'ten_index' AND node_id = 'nd_1'",
        "ix_graph_choices_tenant_node_id",
    ),
    (
        "chunk_work_refs by chunk",
        "SELECT * FROM chunk_work_refs WHERE tenant_id = 'ten_index' AND chunk_id IN ('ch_1', 'ch_2') ORDER BY id",
        "ix_chunk_work_refs_tenant_chunk_id",
    ),
    (
        "chunk_work_refs by (tenant_id, source, ref)",
        "SELECT chunk_id FROM chunk_work_refs WHERE tenant_id = 'ten_index' AND source = 'github' AND ref = '1'",
        "ix_chunk_work_refs_tenant_source_ref",
    ),
    (
        "open questions of one project",
        "SELECT * FROM questions WHERE tenant_id = 'ten_index' AND project_id = 'proj_1' "
        "ORDER BY asked_at, question_id",
        "ix_questions_tenant_project_asked_at_question_id",
    ),
    (
        "open decisions of one project",
        "SELECT * FROM decisions WHERE tenant_id = 'ten_index' AND project_id = 'proj_1' "
        "ORDER BY submitted_at, decision_id",
        "ix_decisions_tenant_project_submitted_at_decision_id",
    ),
    (
        "close_intents pending",
        "SELECT chunk_id, source, ref FROM close_intents WHERE retired_at IS NULL ORDER BY id",
        "ix_close_intents_pending",
    ),
)


@pytest.mark.parametrize(
    "label, sql, index_name", _HOT_PATH_INDEX_SEARCHES, ids=[c[0] for c in _HOT_PATH_INDEX_SEARCHES]
)
def test_hot_path_read_plans_as_an_index_search(tmp_path: Path, label: str, sql: str, index_name: str) -> None:
    engine = _engine(tmp_path)
    with engine.connect() as conn:
        plan = conn.execute(sa.text(f"EXPLAIN QUERY PLAN {sql}")).all()
    assert _plan_uses_index(plan, index_name), (label, plan)


def test_spend_by_node_reads_the_tenant_in_node_order(tmp_path: Path) -> None:
    """Unwindowed, `spend_by_node` reads the tenant's rows through `ix_usage_facts_tenant_node_id`, which already
    yields them grouped by node: no sort."""
    plan = _spend_by_node_plan(tmp_path, OperationalCriteria())
    assert _plan_uses_index(plan, "ix_usage_facts_tenant_node_id"), plan
    assert not any("TEMP B-TREE FOR GROUP BY" in str(row) for row in plan), plan


def test_spend_by_node_windowed_seeks_the_tenant_range_and_sorts_for_group_by(tmp_path: Path) -> None:
    """Windowed, `spend_by_node` searches the tenant's window through `ix_usage_facts_tenant_recorded_at_id` and the
    `GROUP BY` sorts the window's rows in a temp B-tree: the range is the more selective predicate."""
    plan = _spend_by_node_plan(tmp_path, OperationalCriteria(since=_NOW, until=_NOW))
    assert _plan_uses_index(plan, "ix_usage_facts_tenant_recorded_at_id"), plan
    assert any("TEMP B-TREE FOR GROUP BY" in str(row) for row in plan), plan


def _spend_by_node_plan(tmp_path: Path, criteria: OperationalCriteria) -> Sequence[Row[Any]]:
    engine = _engine(tmp_path)
    compiled = str(
        spend_by_node_stmt(hub_store_connections(engine), criteria).compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.connect() as conn:
        return conn.execute(sa.text(f"EXPLAIN QUERY PLAN {compiled}")).all()


def test_spend_by_model_groups_the_tenants_usage_facts_with_a_sort(tmp_path: Path) -> None:
    """No index leads with `model`, so the tenant's rows are read through a tenant-leading index and the
    `GROUP BY` sorts them — a tenant-wide aggregate, like every unwindowed spend rollup."""
    plan = _plan_of(tmp_path, spend_by_model_stmt, OperationalCriteria())
    assert any("USING INDEX ix_usage_facts_tenant" in str(row) for row in plan), plan


def test_a_provenance_filter_probes_usage_facts_per_attempt_through_the_chunk_index(tmp_path: Path) -> None:
    """The attempt `EXISTS` is a correlated probe of `usage_facts` on `(tenant, chunk)`, never a scan per row."""
    plan = _plan_of(tmp_path, duration_window_groups_stmt, OperationalCriteria(model="m-a"))
    assert any("ix_usage_facts_tenant_chunk_id" in str(row) for row in plan), plan
    assert not any("SCAN usage_facts" in str(row) for row in plan), plan


def _plan_of(tmp_path: Path, builder: Any, criteria: OperationalCriteria) -> Sequence[Row[Any]]:
    engine = _engine(tmp_path)
    compiled = str(
        builder(hub_store_connections(engine), criteria).compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.connect() as conn:
        return conn.execute(sa.text(f"EXPLAIN QUERY PLAN {compiled}")).all()


def test_visible_segment_ids_supersedes_subquery_plans_as_an_index_search(tmp_path: Path) -> None:
    """`visible_segment_ids_stmt`'s correlated `NOT EXISTS` over `supersedes`
    — the outer read searches the tenant's segments through an index rather than
    scanning the table, and the subquery's own `supersedes` probe plans through
    `ix_transcript_segments_tenant_supersedes`. Compiles the real statement rather than a
    hand-written mirror, so the two can't silently diverge."""
    engine = _engine(tmp_path)
    compiled = str(
        visible_segment_ids_stmt(ScopedStatements(StoreScope(TenantId("ten_index")))).compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.connect() as conn:
        plan = conn.execute(sa.text(f"EXPLAIN QUERY PLAN {compiled}")).all()
    assert any(str(row[3]).startswith("SEARCH transcript_segments USING") for row in plan), plan
    assert _plan_uses_index(plan, "ix_transcript_segments_tenant_supersedes"), plan


# --- activity_facts_since's per-source `_bounded` read -------------


# (label, stmt fn, ts_col, pk_col, index name) — the real per-source base-statement
# builder `ChunkEventsStore.activity_facts_since` calls, so the compiled statement
# includes the same joins and `chunk_deleted` anti-join production issues, not a
# hand-written mirror that could diverge.
def _chunk_grouped_source(stmts: ScopedStatements, deleted: Select[Any]) -> Select[Any]:
    return chunk_grouped_stmt(stmts)


def _chunk_deleted_source(stmts: ScopedStatements, deleted: Select[Any]) -> Select[Any]:
    return chunk_deleted_activity_stmt(stmts)


_ActivitySource = tuple[
    str, Callable[[ScopedStatements, Select[Any]], Select[Any]], sa.Column[Any], sa.Column[Any], str
]
_ACTIVITY_FEED_SOURCES: tuple[_ActivitySource, ...] = (
    ("chunks", chunk_minted_stmt, s.chunks.c.minted_at, s.chunks.c.chunk_id, "ix_chunks_tenant_minted_at_chunk_id"),
    (
        "transitions",
        transitions_activity_stmt,
        s.transitions.c.recorded_at,
        s.transitions.c.transition_id,
        "ix_transitions_tenant_recorded_at_transition_id",
    ),
    (
        "route_created",
        route_created_activity_stmt,
        s.route_created.c.created_at,
        s.route_created.c.route_id,
        "ix_route_created_tenant_created_at_route_id",
    ),
    (
        "chunk_migrations",
        chunk_migrations_activity_stmt,
        s.chunk_migrations.c.recorded_at,
        s.chunk_migrations.c.migration_id,
        "ix_chunk_migrations_tenant_recorded_at_migration_id",
    ),
    (
        "decisions",
        decisions_activity_stmt,
        s.decisions.c.submitted_at,
        s.decisions.c.decision_id,
        "ix_decisions_tenant_submitted_at_decision_id",
    ),
    (
        "decision_resolutions",
        decision_resolutions_activity_stmt,
        s.decision_resolutions.c.resolved_at,
        s.decision_resolutions.c.decision_id,
        "ix_decision_resolutions_tenant_resolved_at_decision_id",
    ),
    (
        "questions",
        questions_activity_stmt,
        s.questions.c.asked_at,
        s.questions.c.question_id,
        "ix_questions_tenant_asked_at_question_id",
    ),
    (
        "question_answers",
        question_answers_activity_stmt,
        s.question_answers.c.answered_at,
        s.question_answers.c.question_id,
        "ix_question_answers_tenant_answered_at_question_id",
    ),
    (
        "chunk_promoted",
        chunk_promoted_stmt,
        s.chunk_promoted.c.promoted_at,
        s.chunk_promoted.c.id,
        "ix_chunk_promoted_tenant_promoted_at_id",
    ),
    (
        "chunk_grouped",
        _chunk_grouped_source,
        s.chunk_grouped.c.grouped_at,
        s.chunk_grouped.c.id,
        "ix_chunk_grouped_tenant_grouped_at_id",
    ),
    (
        "chunk_restarts",
        chunk_restarts_activity_stmt,
        s.chunk_restarts.c.recorded_at,
        s.chunk_restarts.c.id,
        "ix_chunk_restarts_tenant_recorded_at_id",
    ),
    (
        "escalations",
        escalations_activity_stmt,
        s.escalations.c.recorded_at,
        s.escalations.c.id,
        "ix_escalations_tenant_recorded_at_id",
    ),
    (
        "requeues",
        requeues_activity_stmt,
        s.requeues.c.requeued_at,
        s.requeues.c.id,
        "ix_requeues_tenant_requeued_at_id",
    ),
    (
        "route_released",
        route_released_activity_stmt,
        s.route_released.c.released_at,
        s.route_released.c.id,
        "ix_route_released_tenant_released_at_id",
    ),
    (
        "chunk_pause_facts",
        chunk_pause_facts_activity_stmt,
        s.chunk_pause_facts.c.set_at,
        s.chunk_pause_facts.c.id,
        "ix_chunk_pause_facts_tenant_set_at_id",
    ),
    (
        "chunk_stopped",
        chunk_stopped_activity_stmt,
        s.chunk_stopped.c.stopped_at,
        s.chunk_stopped.c.id,
        "ix_chunk_stopped_tenant_stopped_at_id",
    ),
    (
        "chunk_completed",
        chunk_completed_activity_stmt,
        s.chunk_completed.c.completed_at,
        s.chunk_completed.c.id,
        "ix_chunk_completed_tenant_completed_at_id",
    ),
    (
        "chunk_deleted",
        _chunk_deleted_source,
        s.chunk_deleted.c.deleted_at,
        s.chunk_deleted.c.id,
        "ix_chunk_deleted_tenant_deleted_at_id",
    ),
)


@pytest.mark.parametrize(
    "table, stmt_fn, ts_col, pk_col, index_name", _ACTIVITY_FEED_SOURCES, ids=[c[0] for c in _ACTIVITY_FEED_SOURCES]
)
def test_activity_feed_source_bounded_read_plans_as_an_index_search_with_no_sort(
    tmp_path: Path, table: str, stmt_fn: Any, ts_col: Any, pk_col: Any, index_name: str
) -> None:
    engine = _engine(tmp_path)
    stmts = hub_store_connections(engine)
    since = datetime(2020, 1, 1, tzinfo=UTC)
    stmt = bounded_stmt(
        stmt_fn(stmts, deleted_chunk_ids_stmt(stmts)), ts_col=ts_col, pk_col=pk_col, since=since, limit=50
    )
    compiled = str(stmt.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))
    with engine.connect() as conn:
        plan = conn.execute(sa.text(f"EXPLAIN QUERY PLAN {compiled}")).all()
    assert _plan_uses_index(plan, index_name), (table, plan)
    assert _no_temp_btree_for_order_by(plan), (table, plan)


# --- the board's done floor, and the per-chunk terminal probes beside its index -------------------

_BY_FINISH = "ix_transitions_tenant_to_node_id_recorded_at"
_COMPLETIONS_BY_FINISH = "ix_chunk_completed_tenant_completed_at_id"


def _only_project(engine: Engine) -> ProjectId:
    with engine.connect() as conn:
        return ProjectId(conn.execute(sa.text("SELECT project_id FROM projects")).scalar_one())


def _issued_plans(engine: Engine, read: Callable[[], object]) -> list[tuple[str, Sequence[Row[Any]]]]:
    """Each statement ``read`` really issues, with its plan under the parameters it bound."""
    with capture_statements(engine) as statements:
        read()
    with engine.connect() as conn:
        return [(sql, conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", params).all()) for sql, params in statements]


def _newest_done_plans(engine: Engine, project: ProjectId | None) -> list[Sequence[Row[Any]]]:
    record = chunk_stores(engine, SystemClock()).record
    return [plan for _, plan in _issued_plans(engine, lambda: record.newest_done(limit=10, project=project))]


def _walk_plan(engine: Engine, monkeypatch: pytest.MonkeyPatch, *, project: bool) -> Sequence[Row[Any]]:
    """The plan of the ranking from finishing facts — a project's, by holding more chunks than the cutoff."""
    monkeypatch.setattr(chunk_record_store, "_PROJECT_RANKED_FROM_CHUNKS", 0)
    return _newest_done_plans(engine, _only_project(engine) if project else None)[-1]


def _arm_of(plan: Sequence[Row[Any]], index_name: str) -> int:
    """The id of the plan node reading through ``index_name`` as its own outer loop."""
    pattern = re.compile(rf"SEARCH (?:terminal_transition|ranked_completion) USING INDEX {index_name} ")
    (parent,) = [row[1] for row in plan if pattern.search(row[3])]
    return parent


@pytest.mark.parametrize("project", [False, True], ids=["every_project", "one_project"])
def test_newest_done_reads_both_arms_in_finish_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: bool
) -> None:
    plan = _walk_plan(_engine(tmp_path), monkeypatch, project=project)
    arms = {_arm_of(plan, _BY_FINISH), _arm_of(plan, _COMPLETIONS_BY_FINISH)}
    # A sort within one instant (``FOR LAST TERM OF ORDER BY``) still stops at the limit; a full one does not.
    assert not [row for row in plan if row[1] in arms and row[3] == "USE TEMP B-TREE FOR ORDER BY"], plan
    assert not any(row[3].startswith("SCAN transitions") for row in plan), plan
    if not project:
        assert not any(re.search(r"\b(?:SEARCH|SCAN) chunks\b", row[3]) for row in plan), plan


def test_newest_done_tests_the_project_before_any_other_candidate_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _walk_plan(_engine(tmp_path), monkeypatch, project=True)
    for index_name in (_BY_FINISH, _COMPLETIONS_BY_FINISH):
        arm = _arm_of(plan, index_name)
        first = next(row[0] for row in plan if row[1] == arm and row[3].startswith("CORRELATED"))
        assert any(row[1] == first and row[3].startswith("SEARCH chunks ") for row in plan), plan


@pytest.mark.parametrize(("cutoff", "from_chunks"), [(1, True), (0, False)], ids=["at_the_cutoff", "past_it"])
def test_newest_done_ranks_a_project_at_or_under_the_cutoff_from_its_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cutoff: int, from_chunks: bool
) -> None:
    """The project holds one chunk. Counting its chunks seeks them by project, as does ranking from them, which
    walks no finishing fact in finish order."""
    engine = _engine(tmp_path)
    monkeypatch.setattr(chunk_record_store, "_PROJECT_RANKED_FROM_CHUNKS", cutoff)
    count, ranking = _newest_done_plans(engine, _only_project(engine))
    assert any("(tenant_id=? AND project_id=?" in row[3] for row in count), count
    walked = any(_BY_FINISH in row[3] and "(tenant_id=? AND to_node_id=?)" in row[3] for row in ranking)
    assert walked is not from_chunks, ranking
    by_project = any(
        row[1] == 0 and row[3].startswith("SEARCH chunks ") and "(tenant_id=? AND project_id=?" in row[3]
        for row in ranking
    )
    assert by_project is from_chunks, ranking


_TERMINAL_PROBE_READS: dict[str, Callable[[Engine], object]] = {
    "list_page": lambda e: chunk_stores(e, SystemClock()).record.list_page(limit=50, done_since=_NOW),
    "done_since_count": lambda e: ChunkFactsStore(hub_store_connections(e), SystemClock()).done_since_count(_NOW),
    "status_counts": lambda e: ChunkFactsStore(hub_store_connections(e), SystemClock()).status_counts(),
    "newest_done_of_a_small_project": lambda e: chunk_stores(e, SystemClock()).record.newest_done(
        limit=10, project=_only_project(e)
    ),
    "load_live_statuses": lambda e: ChunkFactsStore(hub_store_connections(e), SystemClock()).load_live_statuses(),
    "env_timeline_routes": lambda e: EnvTimelineStore(hub_store_connections(e)).routes(
        since=_NOW, until=_NOW + timedelta(days=1), project=None
    ),
}

# A probe that names the node reached: a terminal alias of the shared predicates, or the env timeline's own
# bare ``transitions`` seek, which its plan covers from the index.
_TERMINAL_PROBE = re.compile(r"SEARCH (?:terminal_transition|ranked_terminal) |SEARCH transitions USING COVERING ")


@pytest.mark.parametrize("read", _TERMINAL_PROBE_READS)
def test_a_terminal_probe_seeks_transitions_by_chunk_and_node(tmp_path: Path, read: str) -> None:
    """With no statistics, SQLite could serve these from the finish-order index and walk every done transition for
    each chunk."""
    engine = _engine(tmp_path)
    plans = _issued_plans(engine, lambda: _TERMINAL_PROBE_READS[read](engine))
    probes = [row[3] for _, plan in plans for row in plan if _TERMINAL_PROBE.search(row[3])]
    assert probes, plans
    for detail in probes:
        assert "(tenant_id=? AND chunk_id=? AND to_node_id=?" in detail, detail


@dataclass(frozen=True)
class _Seeded:
    engine: Engine
    clock: FixedClock


def test_a_chunks_transitions_load_as_recorded(tmp_path: Path) -> None:
    """Oldest first, with no sort, whatever node each reached: the index led by ``to_node_id`` would hand them back
    by node."""
    engine = _engine(tmp_path)
    world = _Seeded(engine, FixedClock(_NOW))
    for epoch, node, hours in ((1, "nd_c", 3), (2, "nd_b", 2), (3, "nd_a", 1)):
        transition(world, "ch_1", node, epoch=epoch, ago=timedelta(hours=hours))
    facts = ChunkFactsStore(hub_store_connections(engine), world.clock)

    plans = _issued_plans(engine, lambda: facts.load_facts("ch_1"))
    (plan,) = [plan for sql, plan in plans if "FROM transitions" in sql]
    assert _plan_uses_index(plan, "ix_transitions_tenant_chunk_id_recorded_at"), plan
    assert _no_temp_btree_for_order_by(plan), plan
    loaded = facts.load_facts("ch_1")
    assert loaded is not None
    assert [t.to_node_id for t in loaded.transitions] == ["nd_c", "nd_b", "nd_a"]
