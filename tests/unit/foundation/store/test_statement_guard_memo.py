"""The statement guard's per-shape verdict cache (unit tier).

A verdict is remembered under the statement's SQLAlchemy cache key with its parameter keys, so bound values share one
and an insert's column names do not; a remembered violation refuses every later execution, for the tenant guard and the
runner guard alike; a statement without a cache key is walked every time; the cache is bounded; a statement naming a
table of another ``MetaData`` is not remembered, so the cache keeps no foreign schema alive."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.sql.elements import ClauseElement

from winter_fleet.foundation.store import statement_guard
from winter_fleet.foundation.store.statement_guard import KeyedStatementGuard, Walk
from winter_fleet.hub.store import schema as hub_schema
from winter_fleet.hub.store.tenant_guard import TenantStatementGuard, UnscopedTenantStatement
from winter_fleet.runner.store import schema as runner_schema
from winter_fleet.runner.store.runner_guard import RUNNER_GUARD, UnscopedRunnerStatement

_hub_guard = TenantStatementGuard(hub_schema.metadata)
_hub_table = next(table for table in hub_schema.metadata.sorted_tables if _hub_guard.guards(table))
_hub_key = "tenant_id"
_leases = runner_schema.leases

_GUARDS: dict[str, tuple[KeyedStatementGuard, sa.Table, str, type[Exception]]] = {
    "tenant": (_hub_guard, _hub_table, _hub_key, UnscopedTenantStatement),
    "runner": (RUNNER_GUARD, _leases, "runner_id", UnscopedRunnerStatement),
}


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    count: list[int] = []
    visit = Walk.visit

    def counting(self: Walk, element: ClauseElement, *args: Any, **kwargs: Any) -> None:
        if not self.started:
            count.append(1)
        visit(self, element, *args, **kwargs)

    monkeypatch.setattr(statement_guard.Walk, "visit", counting)
    return count


@pytest.fixture(params=list(_GUARDS))
def guard_case(request: pytest.FixtureRequest) -> tuple[KeyedStatementGuard, sa.Table, str, type[Exception]]:
    guard, table, key, error = _GUARDS[request.param]
    return (
        KeyedStatementGuard(guard.metadata, guard.scoping, exempt_option=guard.exempt_option, unscoped=guard.unscoped),
        table,
        key,
        error,
    )


def test_an_unscoped_shape_is_refused_every_time_it_executes(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]], walks: list[int]
) -> None:
    guard, table, _key, error = guard_case
    statement = sa.select(table)
    messages: list[str] = []
    for _ in range(2):
        with pytest.raises(error) as raised:
            guard.check(statement)
        messages.append(str(raised.value))
    assert messages[0] == messages[1]
    assert len(walks) == 1


def test_statements_differing_only_in_bound_values_share_one_verdict(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]], walks: list[int]
) -> None:
    guard, table, key, _error = guard_case
    first = sa.select(table).where(table.c[key] == "a")
    second = sa.select(table).where(table.c[key] == "b")
    guard.check(first)
    guard.check(second)
    guard.check(first)
    assert len(walks) == 1


def test_inserts_differing_in_parameter_keys_do_not_share_a_verdict(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]], walks: list[int]
) -> None:
    guard, table, key, error = guard_case
    statement = sa.insert(table)
    guard.check(statement, parameter_keys=frozenset({key}))
    with pytest.raises(error):
        guard.check(statement, parameter_keys=frozenset())
    guard.check(statement, parameter_keys=frozenset({key}))
    assert len(walks) == 2


def test_a_statement_without_a_cache_key_is_walked_every_time(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]],
    walks: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard, table, key, _error = guard_case
    statement = sa.select(table).where(table.c[key] == "a")

    def no_cache_key(self: object) -> None:
        return None

    monkeypatch.setattr(type(statement), "_generate_cache_key", no_cache_key)
    guard.check(statement)
    guard.check(statement)
    assert len(walks) == 2


def test_the_verdict_cache_is_bounded(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]], monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, table, key, _error = guard_case
    monkeypatch.setattr(statement_guard, "_VERDICT_CACHE_SIZE", 3)
    for index in range(10):
        guard.check(sa.select(table.c[key], sa.literal_column(f"c{index}", sa.Integer)).where(table.c[key] == "a"))
    assert len(guard.verdicts) == 3


def _foreign_select(own: sa.Table, key: str, foreign: sa.Table) -> sa.Executable:
    return sa.select(foreign.c.id)


def _foreign_insert(own: sa.Table, key: str, foreign: sa.Table) -> sa.Executable:
    return sa.insert(foreign).values(id=1)


def _foreign_join(own: sa.Table, key: str, foreign: sa.Table) -> sa.Executable:
    return sa.select(own.c[key]).join_from(own, foreign, sa.true()).where(own.c[key] == "a")


def _foreign_subquery(own: sa.Table, key: str, foreign: sa.Table) -> sa.Executable:
    inner = sa.select(foreign.c.id).subquery()
    return sa.select(own.c[key]).where(own.c[key] == "a", sa.exists(sa.select(inner.c.id)))


@pytest.mark.parametrize("build", [_foreign_select, _foreign_insert, _foreign_join, _foreign_subquery])
def test_a_statement_naming_a_foreign_table_does_not_keep_its_metadata_alive(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]],
    build: Callable[[sa.Table, str, sa.Table], sa.Executable],
    walks: list[int],
) -> None:
    guard, table, key, _error = guard_case
    foreign_metadata = sa.MetaData()
    foreign = sa.Table("reflected", foreign_metadata, sa.Column("id", sa.Integer))
    statement = build(table, key, foreign)
    guard.check(statement)
    guard.check(statement)
    reference = weakref.ref(foreign_metadata)
    del foreign_metadata, foreign, statement
    gc.collect()
    assert reference() is None
    assert len(walks) == 2


def test_a_statement_over_only_its_own_tables_is_walked_once_per_shape(
    guard_case: tuple[KeyedStatementGuard, sa.Table, str, type[Exception]], walks: list[int]
) -> None:
    guard, table, key, _error = guard_case
    alias = table.alias()
    statement = sa.select(table.c[key]).join_from(table, alias, table.c[key] == alias.c[key]).where(table.c[key] == "a")
    guard.check(statement)
    guard.check(statement)
    assert len(walks) == 1
