"""The narrowed store's statements (``src/winter_fleet/hub/store/narrowing.py``): a scope covering every project builds
exactly the statements the tenant scoping alone builds, a narrowed one adds each table's declared predicate, the guard
fails a narrowed statement without it, a narrowed scope refuses a write, and every predicate with no index to use is
named."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.sql import ClauseElement
from sqlalchemy.sql.elements import BooleanClauseList
from structlog import get_logger

from winter_fleet.foundation.store.key_scoping import KeyedStatements
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreErrorFactory
from winter_fleet.hub.store.narrowing import UNINDEXED_REACH, NarrowedWrite, linked_through
from winter_fleet.hub.store.scoped import TENANT_SCOPING, ScopedStatements, is_tenant_owned
from winter_fleet.hub.store.table_reach import Parent, reach_of
from winter_fleet.hub.store.tenant_guard import TenantStatementGuard, UnscopedTenantStatement
from winter_fleet.hub.tenancy import AllProjects, StoreScope, TenantId

_T = TenantId("ten_a")
_WHOLE = StoreScope(_T)
_NARROWED = StoreScope(_T, frozenset({"proj_a", "proj_b"}))
_TENANT_TABLES = [table for table in schema.metadata.sorted_tables if is_tenant_owned(table)]


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(compile_kwargs={"render_postcompile": True}))


def test_a_scope_covers_every_project_by_default() -> None:
    assert StoreScope(_T).projects == AllProjects()
    assert not StoreScope(_T).narrowed
    assert StoreScope(_T, frozenset()).narrowed


@pytest.mark.parametrize("table", _TENANT_TABLES, ids=lambda table: table.name)
def test_an_unnarrowed_statement_is_the_text_the_tenant_scoping_alone_builds(table: sa.Table) -> None:
    chunks = schema.chunks.alias("c")

    def built(b: KeyedStatements) -> list[str]:
        return [
            _sql(b.select(table)),
            _sql(sa.select(b.exists(table))),
            _sql(b.select(b.scope_join(chunks, table, sa.true(), isouter=True))),
            _sql(b.select(b.scope_join(chunks, table, sa.true()))),
        ]

    assert built(ScopedStatements(_WHOLE)) == built(KeyedStatements(TENANT_SCOPING, _T))


def _predicate_sql(table: sa.Table) -> str:
    where = ScopedStatements(_NARROWED).select(table).whereclause
    assert where is not None
    return _sql(where)


def test_a_project_reached_table_is_narrowed_by_its_own_project() -> None:
    assert "projects.project_id IN ('proj_a', 'proj_b')" in _sql_literal(
        ScopedStatements(_NARROWED).select(schema.projects)
    )


def _sql_literal(statement: ClauseElement) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.parametrize(
    ("table", "through"),
    [
        (schema.artifacts, ["chunks_1.chunk_id = artifacts.chunk_id"]),
        (schema.question_answers, ["questions_1.question_id = question_answers.question_id"]),
        (
            schema.hub_turns,
            [
                "flow_submissions_1.submission_id = hub_turns.submission_id",
                "chunks_1.chunk_id = flow_submissions_1.chunk_id",
            ],
        ),
        (
            schema.chunk_dependencies,
            [
                "chunks_1.chunk_id = chunk_dependencies.dependent_chunk_id",
                "chunks_2.chunk_id = chunk_dependencies.prerequisite_chunk_id",
            ],
        ),
        (schema.work_sources, ["project_source_links_1.work_source_id = work_sources.work_source_id"]),
        (schema.flows, ["project_repository_links_1.repository_id = flows.repository_id"]),
        (
            schema.transcript_event_derivations,
            ["transcript_segments_1.segment_id = transcript_event_derivations.segment_id"],
        ),
    ],
    ids=lambda value: value.name if isinstance(value, sa.Table) else "",
)
def test_a_table_reached_through_another_row_is_narrowed_by_that_rows_own_predicate(
    table: sa.Table, through: list[str]
) -> None:
    sql = _predicate_sql(table)
    for correlation in through:
        assert correlation in sql
    assert "project_id IN" in sql


def test_a_shared_table_is_not_narrowed_and_a_tenant_table_returns_nothing() -> None:
    assert _predicate_sql(schema.graphs) == "graphs.tenant_id = :tenant_id_1"
    assert _predicate_sql(schema.secrets) == "secrets.tenant_id = :tenant_id_1 AND false"


def test_the_guard_passes_a_narrowed_statement_the_builders_made() -> None:
    guard = TenantStatementGuard(schema.metadata)
    builders = ScopedStatements(_NARROWED)
    for table in _TENANT_TABLES:
        guard.check_narrowed(builders.select(table))
    guard.check_narrowed(
        builders.select(
            builders.scope_join(
                schema.chunks, schema.questions, schema.chunks.c.chunk_id == schema.questions.c.chunk_id, isouter=True
            )
        )
    )


@pytest.mark.parametrize(
    "statement",
    [
        sa.select(schema.chunks).where(schema.chunks.c.tenant_id == _T),
        sa.select(schema.artifacts.c.chunk_id).where(schema.artifacts.c.tenant_id == _T),
        ScopedStatements(_WHOLE).select(schema.questions),
        ScopedStatements(_WHOLE).select(schema.secrets),
    ],
    ids=["a raw read", "a raw read of one column", "a tenant-wide project read", "a tenant-wide tenant read"],
)
def test_the_guard_fails_a_narrowed_statement_without_its_reach_predicate(statement: Any) -> None:
    with pytest.raises(UnscopedTenantStatement, match="without its reach predicate"):
        TenantStatementGuard(schema.metadata).check_narrowed(statement)


def _second_uses() -> list[Any]:
    builders = ScopedStatements(_NARROWED)
    chunks = schema.chunks
    raw_ids = sa.select(chunks.c.chunk_id).where(chunks.c.tenant_id == _T)
    return [
        sa.union(builders.select(chunks, chunks.c.chunk_id), raw_ids),
        builders.select(chunks).where(chunks.c.chunk_id.in_(raw_ids)),
        builders.select(chunks).where(
            KeyedStatements(TENANT_SCOPING, _T).exists(
                schema.artifacts, schema.artifacts.c.chunk_id == chunks.c.chunk_id
            )
        ),
    ]


@pytest.mark.parametrize("index", range(3), ids=["a union arm", "a subquery", "a correlated subquery of another table"])
def test_the_guard_judges_each_select_by_its_own_predicates(index: int) -> None:
    with pytest.raises(UnscopedTenantStatement, match="without its reach predicate"):
        TenantStatementGuard(schema.metadata).check_narrowed(_second_uses()[index])


def test_the_guard_passes_a_union_and_a_subquery_each_built_narrowed() -> None:
    guard = TenantStatementGuard(schema.metadata)
    builders = ScopedStatements(_NARROWED)
    chunks = schema.chunks
    ids = builders.select(chunks, chunks.c.chunk_id)
    guard.check_narrowed(sa.union(ids, builders.select(chunks, chunks.c.chunk_id)))
    guard.check_narrowed(builders.select(chunks).where(chunks.c.chunk_id.in_(ids)))
    guard.check_narrowed(
        builders.select(chunks).where(
            builders.exists(schema.artifacts, schema.artifacts.c.chunk_id == chunks.c.chunk_id)
        )
    )


def test_a_linked_table_is_narrowed_to_a_link_whose_newest_fact_reads_linked() -> None:
    sql = _predicate_sql(schema.work_sources)
    assert "project_source_link_facts_1.linked IS 1" in sql or "project_source_link_facts_1.linked IS true" in sql
    assert "NOT (EXISTS" in sql
    assert "project_source_link_facts_2.id > project_source_link_facts_1.id" in sql


@pytest.mark.parametrize("isouter", [True, False], ids=["left outer", "inner"])
def test_the_guard_passes_a_scope_join_onto_a_two_parent_table(isouter: bool) -> None:
    builders = ScopedStatements(_NARROWED)
    chunks, dependencies = schema.chunks, schema.chunk_dependencies
    on = chunks.c.chunk_id == dependencies.c.dependent_chunk_id
    TenantStatementGuard(schema.metadata).check_narrowed(
        builders.select(builders.scope_join(chunks, dependencies, on, isouter=isouter))
    )


def test_the_guard_fails_a_two_parent_table_missing_one_parent() -> None:
    builders = ScopedStatements(_NARROWED)
    dependencies = schema.chunk_dependencies
    where = builders.select(dependencies).whereclause
    assert isinstance(where, BooleanClauseList)
    kept = [clause for clause in where.clauses if "prerequisite_chunk_id" not in _sql(clause)]
    with pytest.raises(UnscopedTenantStatement, match="chunk_dependencies without its reach predicate"):
        TenantStatementGuard(schema.metadata).check_narrowed(sa.select(dependencies).where(*kept))


def test_the_guard_fails_an_unpredicated_join_onto_a_two_parent_table() -> None:
    chunks, dependencies = schema.chunks, schema.chunk_dependencies
    statement = (
        ScopedStatements(_NARROWED)
        .select(chunks)
        .join(
            dependencies,
            sa.and_(chunks.c.chunk_id == dependencies.c.dependent_chunk_id, dependencies.c.tenant_id == _T),
            isouter=True,
        )
    )
    with pytest.raises(UnscopedTenantStatement, match="chunk_dependencies without its reach predicate"):
        TenantStatementGuard(schema.metadata).check_narrowed(statement)


def test_the_guard_passes_a_shared_table_read_without_a_predicate() -> None:
    TenantStatementGuard(schema.metadata).check_narrowed(ScopedStatements(_WHOLE).select(schema.graphs))


@pytest.mark.parametrize("opener", ["write", "founding", "teardown"])
def test_a_narrowed_scope_refuses_a_write_before_it_opens_one(opener: str) -> None:
    connections = HubStoreConnections(sa.create_engine("sqlite://"), HubStoreErrorFactory(get_logger("test"))).scoped(
        _NARROWED
    )
    kwargs: dict[str, Any] = {"name": "n", "created_at": None, "created_by": "test"} if opener == "founding" else {}
    with pytest.raises(NarrowedWrite), getattr(connections, opener)("narrowed", **kwargs):
        pass


def _leads(table: sa.Table, column: str) -> bool:
    keys = [[c.name for c in table.primary_key.columns]]
    keys += [[c.name for c in u.columns] for u in table.constraints if isinstance(u, sa.UniqueConstraint)]
    keys += [[c.name for c in index.columns] for index in table.indexes]
    return any(key[:1] == [column] or key[:2] == ["tenant_id", column] for key in keys)


def _indexed(table: sa.Table) -> bool:
    """Whether ``table``'s reach predicate has a key or index to use on the table it filters."""
    match reach_of(table):
        case "project":
            return _leads(table, "project_id")
        case "chunk":
            return _leads(schema.chunks, "chunk_id")
        case Parent() as parent:
            return _leads(parent.table, parent.parent_key(table))
        case tuple() as parents:
            return all(_leads(parent.table, parent.parent_key(table)) for parent in parents)
        case "linked":
            column, links, facts = linked_through(table)
            return _leads(links, column) and _leads(facts, "project_id")
        case _:
            return True


def test_every_predicate_with_no_index_to_use_is_named_and_no_other() -> None:
    assert {table.name for table in _TENANT_TABLES if not _indexed(table)} == set(UNINDEXED_REACH)
