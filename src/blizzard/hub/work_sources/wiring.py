"""The work-source area's registrations: each tenant's work-source registry over its configured records, and the work
ref label it renders, whose single owner this area is.

The registry builds each configured source's client through the tenant's built-object cache, gates its forge calls on
the tenant's forge budgets, holds what they read in the tenant's held reads — kept outside the built-object cache, so
a rebuild or a write through any generation of a client reaches them — and instruments each client through the process's
tracing hook. Whether a close writes to
the forge is read from the live config source on each use. The store-free graph declares them absent."""

from __future__ import annotations

from typing import Any, cast

from blizzard.foundation.platform_tracing.handle import IInstrumentClient
from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.hub.auth.users import IReadUserRepository
from blizzard.hub.domain.chunk.ingest import IWorkRefLabels
from blizzard.hub.domain.chunk.model import WorkRefLabel
from blizzard.hub.domain.chunk.ports.work_sources import IWorkAnnotators, IWorkClosers
from blizzard.hub.domain.config.credentials import IReadCredentialRepository
from blizzard.hub.domain.config.forges import IReadForgeRepository
from blizzard.hub.domain.config.work_sources import IReadWorkSourceRepository
from blizzard.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from blizzard.hub.domain.work_items.editing import WorkItemEditService
from blizzard.hub.domain.work_items.ports import IReadWorkItemRepository
from blizzard.hub.live_config import ConfigObjectCache
from blizzard.hub.settings.source import HubConfigSource
from blizzard.hub.tenancy import STORE_UNAVAILABLE
from blizzard.hub.work_sources.authorizations import IWorkSourceAuthorizations
from blizzard.hub.work_sources.held_reads import HeldReads
from blizzard.hub.work_sources.internal.factory import WorkSourceEntry
from blizzard.hub.work_sources.rate_gate import IWorkSourceRateBudgets
from blizzard.hub.work_sources.refusal_reader import IWorkSourceRefusalReaders
from blizzard.hub.work_sources.source import IWorkSourceRegistry


def work_source_registry(
    records: IReadWorkSourceRepository,
    forges: IReadForgeRepository,
    credentials: IReadCredentialRepository,
    objects: ConfigObjectCache,
    authorizations: IWorkSourceAuthorizations,
    users: IReadUserRepository,
    work_items: IReadWorkItemRepository,
    edits: WorkItemEditService,
    resolution: GardenProposalDeliveryResolution,
    budgets: IWorkSourceRateBudgets,
    hold: HeldReads,
    refusals: IWorkSourceRefusalReaders,
    config: HubConfigSource,
    instrument: IInstrumentClient,
) -> IWorkSourceRegistry:
    """The tenant's work-source registry: its built-in hub source and each configured source it stores."""
    return WorkSourceEntry.registry(
        records=records,
        forges=forges,
        credentials=credentials,
        objects=objects,
        authorizations=authorizations,
        users=users,
        work_item_store=work_items,
        edits=edits,
        resolution=resolution,
        budgets=budgets,
        hold=hold,
        refusals=refusals,
        close_forge_writes_enabled=lambda: config.current().close_forge_writes_enabled,
        instrument_client=instrument,
    )


def work_ref_label(registry: IWorkSourceRegistry) -> WorkRefLabel:
    """How the tenant renders a work ref's source-native token."""
    return registry.label


def work_closers(registry: IWorkSourceRegistry) -> IWorkClosers:
    """The close halves of the tenant's work sources, as the domain's services judge a closure against them."""
    return registry


def work_annotators(registry: IWorkSourceRegistry) -> IWorkAnnotators:
    """The annotate halves of the tenant's work sources, as the forge-status pass marks a source's chunks."""
    return registry


def work_ref_labels(registry: IWorkSourceRegistry) -> IWorkRefLabels:
    """How the tenant's sources and pointers display, as ingest labels a chunk's work refs and trace step hydration
    renders them."""
    return registry


def register(registry: Registry) -> None:
    """Declare the tenant's held work-item reads, its work-source registry, the close and annotate halves and labels the
    domain reads it through, and its work ref label."""
    registry.service(HeldReads, lifetime=Lifetime.TENANT)
    registry.factory(work_source_registry, lifetime=Lifetime.TENANT)
    registry.factory(work_closers, lifetime=Lifetime.TENANT)
    registry.factory(work_annotators, lifetime=Lifetime.TENANT)
    registry.factory(work_ref_labels, lifetime=Lifetime.TENANT)
    registry.factory(work_ref_label, lifetime=Lifetime.TENANT)


def register_absent(registry: Registry) -> None:
    """Declare the held reads, the registry, its closers, annotators, labels and label absent, for the store-free
    graph."""
    registry.absent(port(HeldReads), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkSourceRegistry), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkClosers), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkAnnotators), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkRefLabels), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    # A callable alias keys the label, so it is named as its key rather than as a class.
    registry.absent(port(cast("type[Any]", WorkRefLabel)), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
