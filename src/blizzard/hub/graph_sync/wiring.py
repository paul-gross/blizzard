"""The graph sync's registrations: the packaged-graph mint a tenant's creation runs, each tenant's graph
reconciliation, and the reconciliation accessor the root supplies. The store-free graph declares each absent."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from typing import Any, cast

from blizzard.foundation.clock import IClock
from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.hub.documents.codec import IConfigCodec
from blizzard.hub.domain.graph.actions import HubActionCatalogue
from blizzard.hub.domain.graph.authoring import GraphMintService
from blizzard.hub.domain.graph.model import IReadGraphRepository, IWriteGraphRepository
from blizzard.hub.domain.kernel.locks import HubLock, LockKey
from blizzard.hub.domain.kernel.transactions import IHubTransactions, Transaction
from blizzard.hub.domain.tenancy.administration import PackagedGraphMint
from blizzard.hub.graph_sync import GraphReconciliation, GraphReconciliations, GraphSyncOutcome
from blizzard.hub.graphs import PackagedGraphs
from blizzard.hub.tenancy import STORE_UNAVAILABLE


class _CreationUnits:
    """The units a new tenant's creation mints in: none of its own. The creation's one transaction already holds the
    tenant exclusively — nothing can retire a graph of a tenant not yet committed — and its graphs are bound to that
    transaction, so a mint decides and writes through them with no token of its own."""

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, _CreationUnit())


class _CreationUnit:
    def lock_set(self, *, chunks: Sequence[str] = (), keys: Sequence[LockKey] = (), hub: Sequence[HubLock] = ()) -> Any:
        return None


def packaged_minter(
    clock: IClock, yaml: IConfigCodec, catalogue: HubActionCatalogue, packaged: PackagedGraphs
) -> Callable[[IWriteGraphRepository], list[GraphSyncOutcome]]:
    """Reconciles the packaged set into the graphs it is handed — a new tenant's, on its creation's transaction, so
    its mint is built over those graphs rather than resolved over a tenant's."""

    def mint(graphs: IWriteGraphRepository) -> list[GraphSyncOutcome]:
        return GraphReconciliation(
            GraphMintService(
                graphs=graphs, clock=clock, catalogue=catalogue, transactions=cast(IHubTransactions, _CreationUnits())
            ),
            graphs,
            yaml,
            packaged,
        ).outcomes()

    return mint


def packaged_graph_mint(
    clock: IClock, yaml: IConfigCodec, catalogue: HubActionCatalogue, packaged: PackagedGraphs
) -> PackagedGraphMint:
    """Reconciles the packaged graph set into a new tenant's graphs, on its creation's transaction."""
    return packaged_minter(clock, yaml, catalogue, packaged)


def graph_reconciliation(
    mint: GraphMintService, graphs: IReadGraphRepository, yaml: IConfigCodec, packaged: PackagedGraphs
) -> GraphReconciliation:
    """The tenant's packaged graph set reconciled against its own graphs."""
    return GraphReconciliation(mint, graphs, yaml, packaged)


def register(registry: Registry) -> None:
    """Declare the packaged-graph mint once per process, each tenant's graph reconciliation, and the reconciliation
    accessor the root supplies and binds over its tenant scopes."""
    registry.factory(packaged_graph_mint, lifetime=Lifetime.PROCESS)
    registry.factory(graph_reconciliation, lifetime=Lifetime.TENANT)
    registry.context(port(GraphReconciliations), lifetime=Lifetime.PROCESS)


def register_absent(registry: Registry) -> None:
    """Declare the graph-sync keys absent, for the store-free graph."""
    registry.absent(port(cast("type[Any]", PackagedGraphMint)), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
    registry.absent(port(GraphReconciliation), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(GraphReconciliations), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
