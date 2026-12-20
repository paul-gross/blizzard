"""The work-source area's registrations: each tenant's held work-item reads, the one HTTP client its configured work
sources share, its work-source registry over its configured records, and the work ref label it renders, whose single
owner this area is.

The held reads stand outside the built-object cache (:mod:`~winter_fleet.hub.work_sources.held_reads`). The store-free
graph declares the registrations absent."""

from __future__ import annotations

from typing import Any, cast

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.ingest import IWorkRefLabels
from winter_fleet.hub.domain.chunk.model import WorkRefLabel
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkAnnotators, IWorkClosers
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.config.work_sources import IReadWorkSourceRepository
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.live_config import ConfigObjectCache
from winter_fleet.hub.settings.source import HubConfigSource
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE
from winter_fleet.hub.work_sources.authorizations import IWorkSourceAuthorizations
from winter_fleet.hub.work_sources.held_reads import HeldReads
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient, open_work_source_client
from winter_fleet.hub.work_sources.internal.factory import WorkSourceEntry
from winter_fleet.hub.work_sources.rate_gate import IWorkSourceRateBudgets
from winter_fleet.hub.work_sources.refusal_reader import IWorkSourceRefusalReaders
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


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
    client: WorkSourceClient,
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
        client=client,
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
    """Declare the tenant's held work-item reads, its work-source client and registry, the close and annotate halves
    and labels the domain reads it through, and its work ref label."""
    registry.service(HeldReads, lifetime=Lifetime.TENANT)
    registry.resource(open_work_source_client, lifetime=Lifetime.TENANT)
    registry.factory(work_source_registry, lifetime=Lifetime.TENANT)
    registry.factory(work_closers, lifetime=Lifetime.TENANT)
    registry.factory(work_annotators, lifetime=Lifetime.TENANT)
    registry.factory(work_ref_labels, lifetime=Lifetime.TENANT)
    registry.factory(work_ref_label, lifetime=Lifetime.TENANT)


def register_absent(registry: Registry) -> None:
    """Declare the held reads, the client, the registry, its closers, annotators, labels and label absent, for the
    store-free graph."""
    registry.absent(port(HeldReads), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(WorkSourceClient), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkSourceRegistry), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkClosers), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkAnnotators), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IWorkRefLabels), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    # A callable alias keys the label, so it is named as its key rather than as a class.
    registry.absent(port(cast("type[Any]", WorkRefLabel)), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
