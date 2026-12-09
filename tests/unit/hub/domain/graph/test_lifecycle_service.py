"""GraphLifecycleService (unit tier) — the operator's retire/re-enable brake over one
specific ``graph_id``, facts only.

A fake stands in for the store — only ``record_lifecycle`` is meaningfully implemented;
every other seam raises loudly if called (``bzh:domain-core`` — no store, no tokens).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from blizzard.foundation.clock import FixedClock
from blizzard.hub.domain.graph.lifecycle import GraphLifecycleService
from blizzard.hub.domain.graph.model import Graph, IWriteGraphRepository, graph_name_lock
from tests.support.fake_transactions import FakeTransactions

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_GRAPH = Graph(graph_id="gr_1", name="alpha", entry_node_id="nd_1", nodes=[], edges=[], created_at=_T0)


@dataclass
class _FakeGraphRepo:
    """Only ``record_lifecycle`` is live; anything else is a bug."""

    recorded: list[tuple[str, bool, str, datetime]] = field(default_factory=list[tuple[str, bool, str, datetime]])
    tokens: list[object] = field(default_factory=list[object])

    def record_lifecycle(
        self, graph_id: str, *, retired: bool, at: datetime, by: str, transaction: object = None
    ) -> None:
        self.recorded.append((graph_id, retired, by, at))
        self.tokens.append(transaction)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"GraphLifecycleService should not touch {name!r}")


def _as_write_repo(repo: _FakeGraphRepo) -> IWriteGraphRepository:
    """Assert the fake satisfies the Protocol GraphLifecycleService depends on (see module docstring)."""
    return cast(IWriteGraphRepository, repo)


def test_retire_records_a_retired_true_fact() -> None:
    clock = FixedClock(instant=_T0)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.retire(_GRAPH, by="operator")

    assert repo.recorded == [("gr_1", True, "operator", _T0)]


def test_enable_records_a_retired_false_fact() -> None:
    clock = FixedClock(instant=_T0)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.enable(_GRAPH, by="operator")

    assert repo.recorded == [("gr_1", False, "operator", _T0)]


def test_retire_twice_is_a_harmless_no_op() -> None:
    """Idempotent by repetition: the second retire is just another newest-wins fact."""
    clock = FixedClock(instant=_T0)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.retire(_GRAPH, by="operator")
    service.retire(_GRAPH, by="operator")

    assert repo.recorded == [("gr_1", True, "operator", _T0), ("gr_1", True, "operator", _T0)]


def test_enable_is_idempotent_on_a_never_retired_graph() -> None:
    """Idempotent by repetition, like retire: enabling a graph that was never retired
    appends another ``retired=False`` fact rather than short-circuiting on the read."""
    clock = FixedClock(instant=_T0)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.enable(_GRAPH, by="operator")
    service.enable(_GRAPH, by="operator")

    assert repo.recorded == [("gr_1", False, "operator", _T0), ("gr_1", False, "operator", _T0)]


def test_set_by_is_carried_onto_the_recorded_fact() -> None:
    clock = FixedClock(instant=_T0)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.retire(_GRAPH, by="paul")

    assert repo.recorded == [("gr_1", True, "paul", _T0)]


def test_retire_uses_the_injected_clock_not_the_wall_clock() -> None:
    later = datetime(2026, 6, 1, tzinfo=UTC)
    clock = FixedClock(instant=later)
    repo = _FakeGraphRepo()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=clock, transactions=FakeTransactions().as_port())

    service.retire(_GRAPH, by="operator")

    assert repo.recorded == [("gr_1", True, "operator", later)]


def test_retire_and_enable_each_record_through_one_unit_locking_the_graph_name() -> None:
    """Both brakes serialize with a mint decision on the name: one unit each, declaring exactly the name lock, and
    the fact is recorded through that unit's token."""
    repo = _FakeGraphRepo()
    units = FakeTransactions()
    service = GraphLifecycleService(graphs=_as_write_repo(repo), clock=FixedClock(instant=_T0), transactions=units)

    service.retire(_GRAPH, by="operator")
    service.enable(_GRAPH, by="operator")

    assert units.locked_keys == [[graph_name_lock("alpha")], [graph_name_lock("alpha")]]
    assert units.locked_chunks == [[], []]
    assert all(token is not None for token in repo.tokens)
