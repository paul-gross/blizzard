"""The graph sync's registrations: the packaged-graph mint a tenant's creation runs, each tenant's graph
reconciliation, and the reconciliation accessor the root supplies. The store-free graph declares each absent."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.hub.documents.codec import IConfigCodec
from winter_fleet.hub.domain.graph.actions import HubActionCatalogue
from winter_fleet.hub.domain.graph.authoring import GraphMintService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository, IWriteGraphRepository
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.tenancy.administration import PackagedGraphMint
from winter_fleet.hub.domain.urgency.ports import IReadTenantSettings
from winter_fleet.hub.domain.urgency.services import configured_default_graph
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphReconciliations, GraphSyncOutcome
from winter_fleet.hub.graphs import PackagedGraphs
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE


class _NoUnits:
    """Units a new tenant's creation never opens: its one transaction already holds the tenant exclusively, so its
    reconciliation is ``exclusive`` and mints through graphs bound to that transaction."""

    def begin(self) -> Any:
        raise AssertionError("a tenant's creation mints without opening a unit")


def packaged_minter(
    clock: IClock, yaml: IConfigCodec, catalogue: HubActionCatalogue, packaged: PackagedGraphs
) -> Callable[[IWriteGraphRepository, IWriteMarkIcons], list[GraphSyncOutcome]]:
    """Reconciles the packaged set into the graphs and icons it is handed — a new tenant's, on its creation's
    transaction, so its mint is built over those rather than resolved over a tenant's."""

    def mint(graphs: IWriteGraphRepository, icons: IWriteMarkIcons) -> list[GraphSyncOutcome]:
        return GraphReconciliation(
            GraphMintService(
                graphs=graphs,
                icons=icons,
                clock=clock,
                catalogue=catalogue,
                transactions=cast(IHubTransactions, _NoUnits()),
            ),
            graphs,
            yaml,
            packaged,
            exclusive=True,
        ).outcomes()

    return mint


def packaged_graph_mint(
    clock: IClock, yaml: IConfigCodec, catalogue: HubActionCatalogue, packaged: PackagedGraphs
) -> PackagedGraphMint:
    """Reconciles the packaged graph set into a new tenant's graphs, on its creation's transaction."""
    return packaged_minter(clock, yaml, catalogue, packaged)


def graph_reconciliation(
    mint: GraphMintService,
    graphs: IReadGraphRepository,
    yaml: IConfigCodec,
    packaged: PackagedGraphs,
    settings: IReadTenantSettings,
) -> GraphReconciliation:
    """The tenant's packaged graph set reconciled against its own graphs, the triage graph under the name the tenant's
    settings give the default graph at each reconciliation."""
    return GraphReconciliation(mint, graphs, yaml, packaged, default_name=lambda: configured_default_graph(settings))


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
