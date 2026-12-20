"""Graph retire / re-enable — an operator's reversible brake over a ``graph_id``.

Retiring appends a ``graph.retired`` fact and re-enabling a ``graph.enabled`` one;
newest-fact-wins, so either direction needs no extra bookkeeping. The ``graphs`` row and
its ``definition_yaml`` are never touched — this is append-only, not a mutation.
"""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.graph.model import Graph, IWriteGraphRepository, graph_name_lock
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions


class GraphLifecycleService:
    """Set or clear a graph's retired brake without touching its immutable row.

    Retire and enable each record their fact in a unit holding :func:`graph_name_lock` of the graph's name — the lock
    reconciliation's mint and the default-graph mint decide under — so a mint decision never straddles a brake."""

    def __init__(self, *, graphs: IWriteGraphRepository, clock: IClock, transactions: IHubTransactions) -> None:
        self._graphs = graphs
        self._clock = clock
        self._transactions = transactions

    def retire(self, graph: Graph, *, by: str) -> None:
        """Append ``graph.retired`` — excludes ``graph.graph_id`` from name resolution.

        Idempotent: retiring an already-retired graph just appends another
        ``retired=True`` fact, a harmless no-op via newest-fact-wins.
        """
        self._record(graph, retired=True, by=by)

    def enable(self, graph: Graph, *, by: str) -> None:
        """Append ``graph.enabled`` — restores normal newest-per-name derivation.

        Idempotent: enabling an already-enabled graph (or one with no lifecycle fact at
        all) just appends another ``retired=False`` fact, a harmless no-op.
        """
        self._record(graph, retired=False, by=by)

    def set_follow_latest(self, graph: Graph, *, follow_latest: bool | None, by: str) -> None:
        """Append this graph's follow-latest policy — the tri-state.

        ``None`` reverts to inheriting the configured default; clearing an override is an
        appended fact like any other (pinned by tests/component/hub/api/test_graphs_follow_latest.py).
        """
        fact = graph.policy_fact(follow_latest=follow_latest, at=self._clock.now(), by=by)
        self._graphs.record_policy(fact.graph_id, follow_latest=fact.follow_latest, at=fact.at, by=fact.by)

    def _record(self, graph: Graph, *, retired: bool, by: str) -> None:
        fact = graph.lifecycle_fact(retired=retired, at=self._clock.now(), by=by)
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[graph_name_lock(graph.name)])
            self._graphs.record_lifecycle(
                fact.graph_id, retired=fact.retired, at=fact.at, by=fact.by, transaction=locked
            )
