"""The operational analytics query adapter's statements: every one it executes compiles
under both dialects and stays on the portable expression surface.
Mirrors ``tests/unit/hub/store/internal/test_analytics_event_query_statements.py``'s sweep shape."""

from __future__ import annotations

import ast
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.sql import ClauseElement, visitors
from sqlalchemy.sql.elements import TextClause

from winter_fleet.hub.domain.kernel.pagination import encode_cursor
from winter_fleet.hub.domain.observability.analytics.operational import OperationalCriteria
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal import analytics_operational_store as store_module
from winter_fleet.hub.store.internal.node_names import node_names_stmt
from winter_fleet.hub.store.scoped import ScopedStatements
from winter_fleet.hub.tenancy import StoreScope, TenantId

_STMTS = ScopedStatements(StoreScope(TenantId("ten_analytics")))

#: Every filter set at once, so no branch of the statement builder goes uncompiled.
_CRITERIA = OperationalCriteria(
    graph_id="gr_1",
    source="github",
    since=datetime(2026, 8, 12, tzinfo=UTC),
    until=datetime(2026, 8, 13, tzinfo=UTC),
    model="m-a",
    harness_id="claude_code",
    harness_version="1.0",
)


def _executed_statements() -> dict[str, ClauseElement]:
    m = store_module
    return {
        "lease_min_stmt": m.lease_min_stmt(
            _STMTS,
        ),
        "duration_lease_min_stmt": m.duration_lease_min_stmt(_STMTS, _CRITERIA),
        "source_chunks_stmt": m.source_chunks_stmt(_STMTS, "github"),
        "duration_window_groups_stmt": m.duration_window_groups_stmt(_STMTS, _CRITERIA),
        "duration_rows_stmt": m.duration_rows_stmt(_STMTS, _CRITERIA),
        "spend_filtered_stmt": m.spend_filtered_stmt(_STMTS, _CRITERIA, *s.usage_facts.c),
        "spend_group_stmt": m.spend_group_stmt(_STMTS, _CRITERIA, group_col=s.usage_facts.c.node_id),
        "spend_by_node_stmt": m.spend_by_node_stmt(_STMTS, _CRITERIA),
        "spend_by_graph_stmt": m.spend_by_graph_stmt(_STMTS, _CRITERIA),
        "spend_by_model_stmt": m.spend_by_model_stmt(_STMTS, _CRITERIA),
        "spend_by_chunk_stmt": m.spend_by_chunk_stmt(
            _STMTS, _CRITERIA, cursor=encode_cursor("ch_01J9Z3M0P8QK7V2S4W6X8Y0A1B"), limit=200
        ),
        "judged_distribution_stmt": m.judged_distribution_stmt(_STMTS, _CRITERIA),
        "candidate_lease_epochs_stmt": m.candidate_lease_epochs_stmt(_STMTS, _CRITERIA),
        "candidate_chunk_ids_stmt": m.candidate_chunk_ids_stmt(_STMTS, _CRITERIA),
        "chunk_max_lease_epoch_stmt": m.chunk_max_lease_epoch_stmt(_STMTS, _CRITERIA),
        "chunk_transitions_stmt": m.chunk_transitions_stmt(_STMTS, _CRITERIA),
        "chunk_migrations_stmt": m.chunk_migrations_stmt(_STMTS, _CRITERIA),
        "chunk_bounces_stmt": m.chunk_bounces_stmt(_STMTS, _CRITERIA),
        "chunks_graph_stmt": m.chunks_graph_stmt(_STMTS, _CRITERIA),
        "candidate_graph_ids_stmt": m.candidate_graph_ids_stmt(_STMTS, _CRITERIA),
        "graph_entry_nodes_stmt": m.graph_entry_nodes_stmt(_STMTS, _CRITERIA),
        "node_names_stmt": node_names_stmt(_STMTS, ["nd_1", "nd_2"]),
        "graph_names_stmt": m.graph_names_stmt(_STMTS, ["gr_1", "gr_2"]),
    }


def test_every_statement_the_store_executes_compiles_under_both_dialects() -> None:
    for name, stmt in _executed_statements().items():
        for dialect in (postgresql.dialect(), sqlite.dialect()):
            assert str(stmt.compile(dialect=dialect)), name


@pytest.mark.parametrize("builder_name", ["duration_rows_stmt", "duration_lease_min_stmt"])
def test_duration_statements_narrow_via_a_correlated_subquery_not_a_bound_id_list(builder_name: str) -> None:
    """Pinned structurally — a row-value ``IN (SELECT ...)`` keyed on the whole
    ``(chunk_id, epoch)`` pair, not ``chunk_id`` alone (which still matches a bare
    ``"IN (SELECT"`` check but leaks a migrated chunk's other-graph epoch)."""
    stmt = getattr(store_module, builder_name)(_STMTS, _CRITERIA)
    sql = str(stmt.compile(dialect=sqlite.dialect()))
    assert re.search(r"\(\w+\.chunk_id, \w+\.epoch\) IN \(SELECT", sql), sql


def test_graph_entry_nodes_narrows_via_a_correlated_subquery_not_a_bound_id_list() -> None:
    """``graphs.graph_id`` is a per-mint id, so a materialized list bound one host
    parameter per graph version any chunk has ever run — pinned structurally, the same
    correlated-subquery shape used above."""
    sql = str(store_module.graph_entry_nodes_stmt(_STMTS, _CRITERIA).compile(dialect=sqlite.dialect()))
    assert "graph_id IN (SELECT" in sql, sql


def test_no_statement_the_store_executes_leaves_the_portable_surface() -> None:
    assert store_module.__name__.endswith("analytics_operational_store")  # pins which adapter this sweep covers
    for name, stmt in _executed_statements().items():
        assert type(stmt).__module__.startswith("sqlalchemy.sql."), name
        assert not [e for e in visitors.iterate(stmt) if isinstance(e, TextClause)], name


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="reads store_module.__file__'s own source; under mutmut that file also carries every "
    "generated mutant body, which this sweep would wrongly hold to the same pattern",
)
def test_the_compile_sweep_reaches_every_statement_the_store_can_execute() -> None:
    """Every ``_stmt`` builder has a compile-test entry, even a shared piece never itself
    the direct ``.execute()`` argument, and every actual call site is built by one of
    them — no inline, unbuilt statement bypasses the sweep."""
    builders = {name for name in vars(store_module) if name.endswith("_stmt")}
    assert builders == set(_executed_statements())

    source = ast.parse(Path(store_module.__file__ or "").read_text())
    executed = [
        node.args[0]
        for node in ast.walk(source)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "execute"
    ]
    # 2 durations (rows, lease min — no separate group-existence probe) + 4 spend + outcomes'
    # own 8-query fan-out + the 2 name lookups — one `.execute()` site each.
    assert len(executed) == 16
    for arg in executed:
        built_by_a_builder = (
            isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id.endswith("_stmt")
        )
        assert built_by_a_builder, ast.unparse(arg)


#: Statements whose rows are narrowed by a lease attempt's usage facts, not by a usage fact directly.
_ATTEMPT_NARROWED = [
    "duration_window_groups_stmt",
    "judged_distribution_stmt",
    "candidate_lease_epochs_stmt",
]

#: The statements the failure half must leave whole, because the failed node is inferred from earlier movement.
_LEFT_WHOLE = ["chunk_transitions_stmt", "chunk_migrations_stmt", "chunk_bounces_stmt"]


@pytest.mark.parametrize("builder_name", _ATTEMPT_NARROWED)
def test_an_attempt_statement_carries_a_tenant_scoped_exists_over_usage_facts(builder_name: str) -> None:
    sql = str(getattr(store_module, builder_name)(_STMTS, _CRITERIA).compile(dialect=sqlite.dialect()))
    exists = sql[sql.index("EXISTS") :]
    assert "usage_facts.chunk_id =" in exists and "usage_facts.epoch =" in exists, sql
    assert "usage_facts.tenant_id" in exists, sql
    for column in ("model", "harness_id", "harness_version"):
        assert f"usage_facts.{column} =" in exists, (column, sql)


@pytest.mark.parametrize("builder_name", _ATTEMPT_NARROWED)
def test_no_provenance_leaves_an_attempt_statement_without_the_exists(builder_name: str) -> None:
    sql = str(getattr(store_module, builder_name)(_STMTS, OperationalCriteria()).compile(dialect=sqlite.dialect()))
    assert "EXISTS" not in sql, sql


@pytest.mark.parametrize("builder_name", _LEFT_WHOLE)
def test_a_provenance_filter_never_narrows_the_failure_halfs_whole_history_fetches(builder_name: str) -> None:
    """Their chunk narrowing arrives only through the candidate lease epochs subquery."""
    sql = str(getattr(store_module, builder_name)(_STMTS, _CRITERIA).compile(dialect=sqlite.dialect()))
    assert sql.count("usage_facts.model") == 1 and "usage_facts.epoch" in sql, sql


def test_spend_filters_the_usage_facts_directly_not_by_exists() -> None:
    sql = str(store_module.spend_by_model_stmt(_STMTS, _CRITERIA).compile(dialect=sqlite.dialect()))
    assert "EXISTS" not in sql and "usage_facts.model = " in sql and "GROUP BY usage_facts.model" in sql, sql
