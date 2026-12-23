"""The narrowed reads' wiring: opens a request's narrowed reads (``src/winter_fleet/hub/scopes/narrowed.py``) —
adapters of the request's own, each over its tenant's connections narrowed to the projects the request may read, never
the tenant's shared ones."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.hub.scopes.narrowed import NarrowedChunkReads, NarrowedProjectReads, NarrowedReads
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.tenancy import StoreScope


def open_narrowed_reads(request: Resolver, projects: frozenset[str]) -> NarrowedReads:
    """The reads of ``projects`` beneath ``request``, a request scope's resolver: in its tenant, over its tenant's
    connections and clock."""
    scope = StoreScope(request.get(StoreScope).tenant, projects)
    store = request.get(HubStoreConnections).scoped(scope)
    return NarrowedReads(
        scope=scope,
        chunks=NarrowedChunkReads(ChunkRecordStore(store, request.get(IClock))),
        projects=NarrowedProjectReads(ProjectStore(store)),
    )
