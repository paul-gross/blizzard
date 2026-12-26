"""Opens a request's narrowed reads (``src/winter_fleet/hub/scopes/narrowed.py``): adapters of the request's own, each
over its tenant's connections confined to the projects the request may read, never the tenant's shared ones."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.scopes.narrowed import (
    NarrowedActReads,
    NarrowedCheckReads,
    NarrowedChunkReads,
    NarrowedCredentialReads,
    NarrowedForgeReads,
    NarrowedGraphReads,
    NarrowedHolderReads,
    NarrowedLinkReads,
    NarrowedMarkIcons,
    NarrowedProjectReads,
    NarrowedReads,
    NarrowedReadUnits,
    NarrowedRepositoryReads,
    NarrowedRunnerNames,
    NarrowedUrgencyReads,
    NarrowedWorkContents,
    NarrowedWorkItemReads,
    NarrowedWorkSourceReads,
)
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.act_store import ActStore
from winter_fleet.hub.store.internal.check_definitions import CheckDefinitionStore
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.chunk_work_refs_store import ChunkWorkRefsStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.mark_icon_store import MarkIconStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.transactions import HubReadUnits
from winter_fleet.hub.tenancy import AllProjects, StoreScope
from winter_fleet.hub.work_sources.hub_items import HubItemSource
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


class NarrowedReadsOpener:
    """Opens narrowed reads over one tenant's connections. ``users`` are the hub's people, no project's; ``sources``
    ask a configured source for the items a visible chunk points at."""

    def __init__(
        self,
        connections: HubStoreConnections,
        tenant: StoreScope,
        clock: IClock,
        users: IReadUserRepository,
        sources: IWorkSourceRegistry,
    ) -> None:
        self._connections = connections
        self._tenant = tenant
        self._clock = clock
        self._users = users
        self._sources = sources

    def open(self, projects: AllProjects | frozenset[str], *, tenant_view: bool) -> NarrowedReads:
        scope = StoreScope(self._tenant.tenant, projects)
        store = self._connections.scoped(scope)
        tenants = None if isinstance(projects, AllProjects) else self._connections.scoped(self._tenant)
        graphs = GraphStore(store)
        items = WorkItemStore(store)
        holders = LiveHolderReads(
            work_refs=ChunkWorkRefsStore(store, self._clock), facts=ChunkFactsStore(store, self._clock)
        )
        urgencies = UrgencyReading(
            urgencies=UrgencyStore(store),
            order=UrgencyOrderStore(store),
            settings=TenantSettingsStore(store),
            chunks=UrgencyChunksStore(store),
        )
        return NarrowedReads(
            scope=scope,
            tenant_view=tenant_view,
            units=NarrowedReadUnits(HubReadUnits(store)),
            chunks=NarrowedChunkReads(ChunkRecordStore(store, self._clock)),
            acts=NarrowedActReads(ActStore(store)),
            projects=NarrowedProjectReads(ProjectStore(store)),
            links=NarrowedLinkReads(ProjectLinkStore(store)),
            checks=NarrowedCheckReads(CheckDefinitionStore(store)),
            repositories=NarrowedRepositoryReads(
                RepositoryRecordStore(store), None if tenants is None else RepositoryRecordStore(tenants)
            ),
            work_sources=NarrowedWorkSourceReads(
                WorkSourceRecordStore(store), None if tenants is None else WorkSourceRecordStore(tenants)
            ),
            forges=NarrowedForgeReads(ForgeRecordStore(store)),
            credentials=NarrowedCredentialReads(CredentialRecordStore(store)),
            runners=NarrowedRunnerNames(RunnerRegistryStore(store)),
            urgencies=NarrowedUrgencyReads(urgencies),
            graphs=NarrowedGraphReads(graphs, graphs, graphs),
            icons=NarrowedMarkIcons(MarkIconStore(store)),
            work_items=NarrowedWorkItemReads(items),
            holders=NarrowedHolderReads(holders),
            contents=NarrowedWorkContents(HubItemSource(items, self._users), self._sources, tenant_view=tenant_view),
        )
