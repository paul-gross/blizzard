"""SQLAlchemy adapter for the operational analytics query seam (package-private).
Reads ``transitions``/``lease_facts``/``usage_facts``/``chunk_migrations``
directly. Filtering stays portable SQL (``bzh:sql-portable``);
the business rules live in the domain-owned fold this adapter only fetches and maps
rows for."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import CompoundSelect, Select, func, select, tuple_, union

from blizzard.foundation.ids import Id, IdPrefix
from blizzard.foundation.node_steps import Executor
from blizzard.foundation.store.batching import id_batches
from blizzard.hub.domain.chunk.model import UsageTotal
from blizzard.hub.domain.kernel.pagination import MalformedCursor, decode_cursor, encode_cursor
from blizzard.hub.domain.observability.analytics.operational import (
    ChunkSpendPage,
    DurationStats,
    IReadOperationalAnalytics,
    JudgedChoiceCount,
    LeaseEpoch,
    MigrationMovement,
    OperationalCriteria,
    OutcomeStats,
    SpendStats,
    StepDuration,
    TransitionMovement,
    fold_step_durations,
    group_judged_choices,
    resolve_attempt_failures,
    steps_in_window,
    summarize_durations,
    summarize_outcomes,
)
from blizzard.hub.domain.projects.model import ProjectId
from blizzard.hub.store import schema as s
from blizzard.hub.store.internal.project_reach import chunks_of_project
from blizzard.hub.store.internal.usage_aggregate import usage_aggregate_columns
from blizzard.hub.store.scoped import ScopedConnections, ScopedStatements

# --- statements: nothing below executes a statement built elsewhere, so the unit tier
# compiles the real ones under both dialects (`bzh:sql-portable`).


def _runner_executed_or_entry(t: Any, gn: Any) -> Any:
    """The runner-executed-step restriction, factored once so
    ``duration_window_groups_stmt`` and ``duration_rows_stmt`` — which must agree, since
    the first selects the groups the second fetches rows for — can't silently diverge."""
    return (gn.c.executor == Executor.RUNNER.value) | (t.c.from_node_id.is_(None))


def lease_min_stmt(stmts: ScopedStatements) -> Select[Any]:
    """One row per ``(chunk_id, epoch)``, the earliest ``minted_at`` among any duplicate
    lease rows that pair (A7) — a bare insert with no unique constraint, so a join
    straight to ``lease_facts`` could double-count a step. Deliberately unwindowed —
    ``candidate_lease_epochs_stmt`` dedupes fleet-wide before windowing the deduped
    mint; a window-narrowed variant is ``duration_lease_min_stmt``."""
    t = s.lease_facts
    minted_at = func.min(t.c.minted_at).label("minted_at")
    return stmts.select(t, t.c.chunk_id, t.c.epoch, minted_at).group_by(t.c.chunk_id, t.c.epoch)


def duration_lease_min_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """``lease_min_stmt``, narrowed to ``duration_window_groups_stmt``'s own
    window-admitted ``(chunk_id, epoch)`` groups via a correlated subquery — only those
    groups ever feed the duration fold, so a bare fleet-wide scan on every
    ``durations/*`` request reads far more than the caller's window ever needs."""
    t = s.lease_facts
    groups = duration_window_groups_stmt(stmts, criteria).subquery()
    stmt = stmts.select(t, t.c.chunk_id, t.c.epoch, func.min(t.c.minted_at).label("minted_at"))
    stmt = stmt.where(tuple_(t.c.chunk_id, t.c.epoch).in_(select(groups.c.chunk_id, groups.c.epoch)))
    return stmt.group_by(t.c.chunk_id, t.c.epoch)


def source_chunks_stmt(stmts: ScopedStatements, source: str) -> Select[Any]:
    return stmts.select(s.chunk_work_refs, s.chunk_work_refs.c.chunk_id).where(s.chunk_work_refs.c.source == source)


def _of_criteria_chunks(
    stmts: ScopedStatements, stmt: Select[Any], chunk_id: Any, criteria: OperationalCriteria
) -> Select[Any]:
    """``stmt`` narrowed to the rows whose ``chunk_id`` names a chunk of ``criteria``'s source and project."""
    if criteria.source is not None:
        stmt = stmt.where(chunk_id.in_(source_chunks_stmt(stmts, criteria.source)))
    if criteria.project is not None:
        stmt = stmt.where(chunk_id.in_(chunks_of_project(stmts, ProjectId(criteria.project))))
    return stmt


def duration_window_groups_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Every distinct ``(chunk_id, epoch)`` with a matching runner-step transition in the
    window — which GROUPS the window admits, not which rows survive.
    ``duration_rows_stmt`` fetches each group's full unwindowed history; ``steps_in_window``
    narrows the fold's output back down afterward."""
    t, gn = s.transitions, s.graph_nodes
    nodes = stmts.scope_join(t, gn, t.c.from_node_id == gn.c.node_id, isouter=True)
    stmt = stmts.select(nodes, t.c.chunk_id, t.c.epoch).distinct()
    stmt = stmt.where(_runner_executed_or_entry(t, gn))
    if criteria.graph_id is not None:
        stmt = stmt.where(t.c.graph_id == criteria.graph_id)
    stmt = _of_criteria_chunks(stmts, stmt, t.c.chunk_id, criteria)
    stmt = _of_criteria_attempts(stmts, stmt, t.c.chunk_id, t.c.epoch, criteria)
    if criteria.since is not None:  # the half-open [since, until) bound `steps_in_window` owns, in SQL form
        stmt = stmt.where(t.c.recorded_at >= criteria.since)
    if criteria.until is not None:
        stmt = stmt.where(t.c.recorded_at < criteria.until)
    return stmt


def duration_rows_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Every completed *runner-executed* step for a window-admitted
    ``(chunk_id, epoch)`` group, unwindowed by time — narrowed via a correlated subquery
    over ``duration_window_groups_stmt``, not a materialized id list, so the bind count
    stays independent of the caller's chunk fan-out (``bzh:sql-portable``). Outer-joined
    to ``graph_nodes`` so an entry transition (``from_node_id`` null) survives regardless."""
    t, gn = s.transitions, s.graph_nodes
    cols = (t.c.chunk_id, t.c.epoch, t.c.transition_id, t.c.from_node_id, t.c.to_node_id, t.c.graph_id, t.c.recorded_at)
    stmt = stmts.select(stmts.scope_join(t, gn, t.c.from_node_id == gn.c.node_id, isouter=True), *cols)
    stmt = stmt.where(_runner_executed_or_entry(t, gn))
    groups = duration_window_groups_stmt(stmts, criteria).subquery()
    stmt = stmt.where(tuple_(t.c.chunk_id, t.c.epoch).in_(select(groups.c.chunk_id, groups.c.epoch)))
    return stmt.order_by(t.c.chunk_id, t.c.epoch, t.c.recorded_at, t.c.transition_id)


def _to_transition_movement(row: Any) -> TransitionMovement:
    return TransitionMovement(
        chunk_id=row.chunk_id,
        epoch=row.epoch,
        transition_id=row.transition_id,
        from_node_id=row.from_node_id,
        to_node_id=row.to_node_id,
        graph_id=row.graph_id,
        recorded_at=row.recorded_at,
    )


#: ``spend_by_chunk``'s cursor has one part: the last row's chunk id.
_CURSOR_ARITY = 1


def _decode_chunk_cursor(cursor: str) -> str:
    """``spend_by_chunk``'s cursor: the shared codec over one part, a chunk id."""
    parts = decode_cursor(cursor)
    if len(parts) != _CURSOR_ARITY or not isinstance(parts[0], str):
        raise MalformedCursor(cursor)
    parsed = Id.parse(parts[0])
    if parsed is None or not parsed.has_prefix(IdPrefix.CHUNK):
        raise MalformedCursor(cursor)
    return parts[0]


def _provenance_clauses(criteria: OperationalCriteria) -> list[Any]:
    """The ``usage_facts`` predicates the provenance dimensions name — spend's WHERE and the attempt EXISTS."""
    u = s.usage_facts
    given = (
        (u.c.model, criteria.model),
        (u.c.harness_id, criteria.harness_id),
        (u.c.harness_version, criteria.harness_version),
        (u.c.effort, criteria.effort),
    )
    return [col == value for col, value in given if value is not None]


def _attempt_has_usage(stmts: ScopedStatements, criteria: OperationalCriteria, chunk_id: Any, epoch: Any) -> Any:
    """A correlated ``EXISTS``: the attempt recorded a usage fact matching every provenance dimension."""
    u = s.usage_facts
    inner = stmts.select(u, u.c.chunk_id).where(u.c.chunk_id == chunk_id, u.c.epoch == epoch)
    return inner.where(*_provenance_clauses(criteria)).exists()


def _of_criteria_attempts(
    stmts: ScopedStatements, stmt: Select[Any], chunk_id: Any, epoch: Any, criteria: OperationalCriteria
) -> Select[Any]:
    """``stmt`` narrowed to the attempts ``criteria``'s provenance admits; unchanged without one."""
    if not _provenance_clauses(criteria):
        return stmt
    return stmt.where(_attempt_has_usage(stmts, criteria, chunk_id, epoch))


def spend_filtered_stmt(stmts: ScopedStatements, criteria: OperationalCriteria, *cols: Any) -> Select[Any]:
    """``cols`` over ``usage_facts`` joined to its chunk — every grouping needs the join, since the
    graph filter narrows by the chunk's current graph pin, ``usage_facts`` carrying
    no ``graph_id`` of its own (``spend_by_graph`` documents why that pin, not a
    historical one, is what "this graph" means here)."""
    u, c = s.usage_facts, s.chunks
    stmt = stmts.select(stmts.scope_join(u, c, u.c.chunk_id == c.c.chunk_id), *cols)
    if criteria.graph_id is not None:
        stmt = stmt.where(c.c.graph_id == criteria.graph_id)
    stmt = _of_criteria_chunks(stmts, stmt, u.c.chunk_id, criteria)
    stmt = stmt.where(*_provenance_clauses(criteria))
    if criteria.since is not None:
        stmt = stmt.where(u.c.recorded_at >= criteria.since)
    if criteria.until is not None:
        stmt = stmt.where(u.c.recorded_at < criteria.until)
    return stmt


def spend_group_stmt(stmts: ScopedStatements, criteria: OperationalCriteria, *, group_col: Any) -> Select[Any]:
    """Usage/cost summed in SQL, grouped by ``group_col`` — the aggregate columns
    ``usage_aggregate_columns`` owns."""
    stmt = spend_filtered_stmt(stmts, criteria, group_col.label("key"), *usage_aggregate_columns())
    return stmt.group_by(group_col).order_by(group_col.asc())


def _node_names(stmts: ScopedStatements, node_id: Any) -> tuple[Any, Any]:
    """Scalar lookups of a node's graph name and its own name by primary key, correlated to
    ``node_id`` — null where the id no longer resolves (``usage_facts.node_id`` has no foreign
    key). Scalar subqueries, not joins: ``tests/component/hub/store/internal/test_chunk_fact_table_indexes.py``
    pins the plan."""
    gn, g = s.graph_nodes, s.graphs
    graph_name = (
        stmts.select(stmts.scope_join(g, gn, g.c.graph_id == gn.c.graph_id), g.c.name)
        .where(gn.c.node_id == node_id)
        .scalar_subquery()
    )
    node_name = stmts.select(gn, gn.c.name).where(gn.c.node_id == node_id).scalar_subquery()
    return graph_name, node_name


def spend_by_node_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Each node row names the node and the graph that node belongs to."""
    graph_name, node_name = _node_names(stmts, s.usage_facts.c.node_id)
    stmt = spend_filtered_stmt(
        stmts,
        criteria,
        s.usage_facts.c.node_id.label("key"),
        graph_name.label("graph_name"),
        node_name.label("node_name"),
        *usage_aggregate_columns(),
    )
    return stmt.group_by(s.usage_facts.c.node_id).order_by(s.usage_facts.c.node_id.asc())


def spend_by_graph_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Each graph row names the chunk's *current* pin; null where the pin no longer resolves."""
    c, g = s.chunks, s.graphs
    graph_name = stmts.select(g, g.c.name).where(g.c.graph_id == c.c.graph_id).scalar_subquery()
    cols = (c.c.graph_id.label("key"), graph_name.label("graph_name"), *usage_aggregate_columns())
    stmt = spend_filtered_stmt(stmts, criteria, *cols)
    return stmt.group_by(c.c.graph_id).order_by(c.c.graph_id.asc())


def spend_by_model_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    return spend_group_stmt(stmts, criteria, group_col=s.usage_facts.c.model)


def spend_by_chunk_stmt(
    stmts: ScopedStatements, criteria: OperationalCriteria, *, cursor: str | None, limit: int
) -> Select[Any]:
    """Each page re-runs a full ``GROUP BY chunk_id`` — served by the existing
    ``ix_usage_facts_tenant_chunk_id``, which already covers both the grouping and the
    ``ORDER BY`` with no temp B-tree."""
    u = s.usage_facts
    stmt = spend_group_stmt(stmts, criteria, group_col=u.c.chunk_id)
    if cursor is not None:
        stmt = stmt.where(u.c.chunk_id > _decode_chunk_cursor(cursor))
    return stmt.limit(limit + 1)


def _to_spend_stats(row: Any) -> SpendStats:
    names = row._mapping
    total = UsageTotal.of_grouped_sums(
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_create_tokens=row.cache_create_tokens,
        cost_usd_sum=row.cost_usd,
        estimated_cost_usd_sum=row.estimated_cost_usd,
        estimated_rows=row.estimated_rows,
        both_null_rows=row.both_null_rows,
        null_cost_rows=row.null_cost_rows,
        billed_rows=row.billed_rows,
    )
    return SpendStats(key=row.key, total=total, graph_name=names.get("graph_name"), node_name=names.get("node_name"))


def judged_distribution_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """One row per ``(node, choice)`` matching ``criteria`` — only rows carrying a
    ``choice_name``, anti-joined against ``chunk_bounces`` on ``(chunk_id, epoch)`` so a
    kick-back's own same-epoch routing transition is excluded too. A migration-completed
    step is not counted here either — a documented gap, see ``docs/deployment/analytics.md``."""
    t, b = s.transitions, s.chunk_bounces
    bounced = stmts.scope_join(t, b, (b.c.chunk_id == t.c.chunk_id) & (b.c.epoch == t.c.epoch), isouter=True)
    stmt = stmts.select(bounced, t.c.from_node_id, t.c.choice_name, func.count().label("occurrences"))
    stmt = stmt.where(t.c.from_node_id.is_not(None), t.c.choice_name.is_not(None), b.c.chunk_id.is_(None))
    if criteria.graph_id is not None:
        stmt = stmt.where(t.c.graph_id == criteria.graph_id)
    stmt = _of_criteria_chunks(stmts, stmt, t.c.chunk_id, criteria)
    stmt = _of_criteria_attempts(stmts, stmt, t.c.chunk_id, t.c.epoch, criteria)
    if criteria.since is not None:
        stmt = stmt.where(t.c.recorded_at >= criteria.since)
    if criteria.until is not None:
        stmt = stmt.where(t.c.recorded_at < criteria.until)
    return stmt.group_by(t.c.from_node_id, t.c.choice_name)


def candidate_lease_epochs_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Every deduped ``(chunk_id, epoch, minted_at)`` (A7) whose chunk matches ``source``
    and whose *deduped* mint falls in the window — filtered after the A7 dedup via the
    subquery wrap below, not before it, so the window can't pick a different duplicate as
    "earliest mint" than the dedupe alone would. The graph filter is not pushed here: it
    applies once ``resolve_attempt_failures`` has derived a failed attempt's own graph."""
    sub = lease_min_stmt(stmts).subquery()
    stmt = select(sub.c.chunk_id, sub.c.epoch, sub.c.minted_at)
    stmt = _of_criteria_chunks(stmts, stmt, sub.c.chunk_id, criteria)
    # Only these candidates narrow: movements stay whole, the failed node being inferred from earlier ones.
    stmt = _of_criteria_attempts(stmts, stmt, sub.c.chunk_id, sub.c.epoch, criteria)
    if criteria.since is not None:
        stmt = stmt.where(sub.c.minted_at >= criteria.since)
    if criteria.until is not None:
        stmt = stmt.where(sub.c.minted_at < criteria.until)
    return stmt


def candidate_chunk_ids_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """The candidate lease epochs' own distinct chunk ids, as a correlated subquery
    rather than a materialized id list — avoids binding one host parameter per id,
    unbounded by a caller's window with no `since`/`until`."""
    sub = candidate_lease_epochs_stmt(stmts, criteria).subquery()
    return select(sub.c.chunk_id.distinct())


def chunk_max_lease_epoch_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Each candidate chunk's own newest lease epoch, deliberately unwindowed by
    ``criteria`` — a lease minted outside the window still supersedes an in-window
    epoch (``src/blizzard/hub/domain/observability/analytics/operational.py``'s
    ``resolve_attempt_failures``)."""
    t = s.lease_facts
    stmt = stmts.select(t, t.c.chunk_id, func.max(t.c.epoch).label("max_epoch"))
    return stmt.where(t.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria))).group_by(t.c.chunk_id)


def chunk_transitions_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    """Every transition ever recorded for a candidate chunk — unfiltered by
    ``criteria``'s own window/graph, since a failed attempt's node can resolve from a
    movement predating the window (``src/blizzard/hub/domain/observability/analytics/operational.py``'s
    ``resolve_attempt_failures``)."""
    t = s.transitions
    cols = (t.c.chunk_id, t.c.epoch, t.c.transition_id, t.c.from_node_id, t.c.to_node_id, t.c.graph_id, t.c.recorded_at)
    return stmts.select(t, *cols).where(t.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria)))


def chunk_migrations_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    m = s.chunk_migrations
    cols = (
        m.c.chunk_id,
        m.c.epoch,
        m.c.migration_id,
        m.c.landed_node_id,
        m.c.from_graph_id,
        m.c.to_graph_id,
        m.c.recorded_at,
    )
    return stmts.select(m, *cols).where(m.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria)))


def chunk_bounces_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    b = s.chunk_bounces
    return stmts.select(b, b.c.chunk_id, b.c.epoch).where(b.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria)))


def chunks_graph_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    c = s.chunks
    return stmts.select(c, c.c.chunk_id, c.c.graph_id).where(
        c.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria))
    )


def candidate_graph_ids_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> CompoundSelect[Any]:
    """Every graph id the outcomes fold might index into — a candidate chunk's own pin,
    or a migration's ``to``/``from_graph_id`` (``resolve_attempt_failures``'s no-movement
    fallback can resolve via the latter) — as a correlated subquery, not a materialized
    id list, mirroring ``candidate_chunk_ids_stmt``'s own reason: `graphs.graph_id` is a
    per-mint id, so an unwindowed request binds one parameter per graph version any chunk has ever run."""
    c, m = s.chunks, s.chunk_migrations
    chunk_ids = candidate_chunk_ids_stmt(stmts, criteria)
    return union(
        stmts.select(c, c.c.graph_id).where(c.c.chunk_id.in_(chunk_ids)),
        stmts.select(m, m.c.to_graph_id).where(m.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria))),
        stmts.select(m, m.c.from_graph_id).where(m.c.chunk_id.in_(candidate_chunk_ids_stmt(stmts, criteria))),
    )


def graph_entry_nodes_stmt(stmts: ScopedStatements, criteria: OperationalCriteria) -> Select[Any]:
    g = s.graphs
    graph_ids = candidate_graph_ids_stmt(stmts, criteria)
    return stmts.select(g, g.c.graph_id, g.c.entry_node_id).where(g.c.graph_id.in_(graph_ids))


def node_names_stmt(stmts: ScopedStatements, node_ids: Sequence[str]) -> Select[Any]:
    """Each of ``node_ids``' own name and its graph's, by primary key — an id that no longer
    resolves returns no row."""
    gn, g = s.graph_nodes, s.graphs
    joined = stmts.scope_join(gn, g, gn.c.graph_id == g.c.graph_id)
    return stmts.select(joined, gn.c.node_id, gn.c.name.label("node_name"), g.c.name.label("graph_name")).where(
        gn.c.node_id.in_(node_ids)
    )


def graph_names_stmt(stmts: ScopedStatements, graph_ids: Sequence[str]) -> Select[Any]:
    """Each of ``graph_ids``' own name, by primary key — an id that no longer resolves returns no row."""
    g = s.graphs
    return stmts.select(g, g.c.graph_id, g.c.name).where(g.c.graph_id.in_(graph_ids))


#: The names of an id that no longer resolves.
_UNRESOLVED: tuple[str | None, str | None] = (None, None)


class AnalyticsOperationalStore:
    """Read-only operational-analytics query adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def durations_by_node(self, criteria: OperationalCriteria) -> list[DurationStats]:
        stats = summarize_durations(self._step_durations(criteria), key="node")
        names = self._node_names([row.key for row in stats])
        return [replace(row, graph_name=g, node_name=n) for row in stats for g, n in [names.get(row.key, _UNRESOLVED)]]

    def durations_by_graph(self, criteria: OperationalCriteria) -> list[DurationStats]:
        stats = summarize_durations(self._step_durations(criteria), key="graph")
        names = self._graph_names([row.key for row in stats])
        return [replace(row, graph_name=names.get(row.key)) for row in stats]

    # The folded rows' labels: read after the deciding reads, since a name decides nothing.

    def _node_names(self, node_ids: Sequence[str]) -> dict[str, tuple[str | None, str | None]]:
        """Each resolvable node id's ``(graph_name, node_name)``, one statement per id batch."""
        names: dict[str, tuple[str | None, str | None]] = {}
        if not node_ids:
            return names
        with self._store.read("node_names") as conn:
            for batch in id_batches(node_ids):
                for row in conn.execute(node_names_stmt(self._store, batch)).all():
                    names[row.node_id] = (row.graph_name, row.node_name)
        return names

    def _graph_names(self, graph_ids: Sequence[str]) -> dict[str, str]:
        """Each resolvable graph id's name, one statement per id batch."""
        names: dict[str, str] = {}
        if not graph_ids:
            return names
        with self._store.read("graph_names") as conn:
            for batch in id_batches(graph_ids):
                names.update({row.graph_id: row.name for row in conn.execute(graph_names_stmt(self._store, batch))})
        return names

    def _step_durations(self, criteria: OperationalCriteria) -> list[StepDuration]:
        """No dedicated early-out: an empty admitted-group set makes both statements below's
        correlated subquery empty too, so ``fold_step_durations`` already returns ``[]``.

        Reads every completed step in scope, on purpose; cost grows with history."""
        with self._store.read("step_durations") as conn:
            transition_rows = conn.execute(duration_rows_stmt(self._store, criteria)).all()
            lease_rows = conn.execute(duration_lease_min_stmt(self._store, criteria)).all()
        transitions = [_to_transition_movement(r) for r in transition_rows]
        lease_min_by_epoch = {(r.chunk_id, r.epoch): r.minted_at for r in lease_rows}
        all_rows = fold_step_durations(transitions, lease_min_by_epoch)
        return steps_in_window(all_rows, since=criteria.since, until=criteria.until, graph_id=criteria.graph_id)

    def spend_by_node(self, criteria: OperationalCriteria) -> list[SpendStats]:
        with self._store.read("spend_by_node") as conn:
            rows = conn.execute(spend_by_node_stmt(self._store, criteria)).all()
        return [_to_spend_stats(row) for row in rows]

    def spend_by_graph(self, criteria: OperationalCriteria) -> list[SpendStats]:
        with self._store.read("spend_by_graph") as conn:
            rows = conn.execute(spend_by_graph_stmt(self._store, criteria)).all()
        return [_to_spend_stats(row) for row in rows]

    def spend_by_model(self, criteria: OperationalCriteria) -> list[SpendStats]:
        with self._store.read("spend_by_model") as conn:
            rows = conn.execute(spend_by_model_stmt(self._store, criteria)).all()
        return [_to_spend_stats(row) for row in rows]

    def spend_by_chunk(self, criteria: OperationalCriteria, *, cursor: str | None = None, limit: int) -> ChunkSpendPage:
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        with self._store.read("spend_by_chunk") as conn:
            rows = conn.execute(spend_by_chunk_stmt(self._store, criteria, cursor=cursor, limit=limit)).all()
        page_rows = rows[:limit]
        next_cursor = encode_cursor(page_rows[-1].key) if len(rows) > limit else None
        return ChunkSpendPage(records=[_to_spend_stats(row) for row in page_rows], next_cursor=next_cursor)

    def outcomes_by_node(self, criteria: OperationalCriteria) -> list[OutcomeStats]:
        # Folds all history in scope, on purpose; cost grows with history.
        with self._store.read("outcomes_by_node") as conn:
            judged_rows = conn.execute(judged_distribution_stmt(self._store, criteria)).all()
            lease_rows = conn.execute(candidate_lease_epochs_stmt(self._store, criteria)).all()
            max_epoch_rows = conn.execute(chunk_max_lease_epoch_stmt(self._store, criteria)).all()
            transition_rows = conn.execute(chunk_transitions_stmt(self._store, criteria)).all()
            migration_rows = conn.execute(chunk_migrations_stmt(self._store, criteria)).all()
            bounce_rows = conn.execute(chunk_bounces_stmt(self._store, criteria)).all()
            chunk_graph_rows = conn.execute(chunks_graph_stmt(self._store, criteria)).all()
            graph_entry_rows = conn.execute(graph_entry_nodes_stmt(self._store, criteria)).all()

        judged = group_judged_choices(
            [
                JudgedChoiceCount(from_node_id=r.from_node_id, choice_name=r.choice_name, occurrences=r.occurrences)
                for r in judged_rows
            ]
        )
        failures = resolve_attempt_failures(
            lease_epochs=[LeaseEpoch(chunk_id=r.chunk_id, epoch=r.epoch, minted_at=r.minted_at) for r in lease_rows],
            transitions=[_to_transition_movement(r) for r in transition_rows],
            migrations=[
                MigrationMovement(
                    chunk_id=r.chunk_id,
                    epoch=r.epoch,
                    migration_id=r.migration_id,
                    landed_node_id=r.landed_node_id,
                    from_graph_id=r.from_graph_id,
                    to_graph_id=r.to_graph_id,
                    recorded_at=r.recorded_at,
                )
                for r in migration_rows
            ],
            bounced=[(r.chunk_id, r.epoch) for r in bounce_rows],
            chunk_graph={r.chunk_id: r.graph_id for r in chunk_graph_rows},
            chunk_max_lease_epoch={r.chunk_id: r.max_epoch for r in max_epoch_rows},
            graph_entry_node={r.graph_id: r.entry_node_id for r in graph_entry_rows},
            graph_id_filter=criteria.graph_id,
        )
        stats = summarize_outcomes(judged, failures)
        names = self._node_names([row.node_id for row in stats])
        return [
            replace(row, graph_name=g, node_name=n) for row in stats for g, n in [names.get(row.node_id, _UNRESOLVED)]
        ]


_analytics_operational_store_conforms: type[IReadOperationalAnalytics] = AnalyticsOperationalStore
