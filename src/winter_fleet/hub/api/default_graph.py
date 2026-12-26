"""The graph work ingested without one lands on, for the tenant: the packaged triage graph under the name the tenant's
``default_graph`` setting holds, minted under that name when no graph ever had it."""

from __future__ import annotations

from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.urgency.ports import IReadTenantSettings
from winter_fleet.hub.domain.urgency.services import configured_default_graph
from winter_fleet.hub.graphs import PackagedDefaultGraph


class TenantDefaultGraph:
    """Resolves the tenant's default graph for an ingest — chunk ingest, a work source's new item, an accepted garden
    proposal — reading the setting on every call, so a changed setting decides where the next ingest lands."""

    def __init__(
        self, *, default_graph: DefaultGraphService, packaged: PackagedDefaultGraph, settings: IReadTenantSettings
    ) -> None:
        self._default_graph = default_graph
        self._packaged = packaged
        self._settings = settings

    def ensure(self) -> Graph:
        """The newest enabled graph of the configured name, or the packaged triage graph minted under it when no graph
        ever had it; :class:`~winter_fleet.hub.domain.graph.authoring.DefaultGraphRetired` when every graph of it is
        retired."""
        definition = self._packaged.named(configured_default_graph(self._settings))
        return self._default_graph.ensure_default(definition.doc, definition_yaml=definition.yaml)
