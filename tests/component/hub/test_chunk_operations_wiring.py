"""The chunk operations registrations as the hub container holds them: within a tenant each chunk port, work-item port and
operation is one instance, the operations hold the container's chunk ports, event log and
delete, and the event log publishes on its tenant's broker; across tenants the instances differ (component tier)."""

from __future__ import annotations

from pathlib import Path

from tests.support.chunk_stores import tenant_chunk_stores
from tests.support.scaffolding import HubHarness, add_tenant, build_hub, default_tenant
from winter_fleet.hub.domain.chunk.dependencies import DependencyService
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.ingest import IngestService, IWorkItemProjectRead
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.flow_submissions import IReadChunkFlowSubmissions
from winter_fleet.hub.domain.chunk.ports.lifecycle import IReadChunkLifecycleRepository, IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.chunk.ports.queue import IReadChunkQueueRepository, IWriteChunkQueueRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository, IWriteChunkRecordRepository
from winter_fleet.hub.domain.operations.complete import CompleteService
from winter_fleet.hub.domain.operations.delete import DeleteService, IHubItemWithdrawals
from winter_fleet.hub.domain.operations.demote import DemoteService
from winter_fleet.hub.domain.operations.edit import EditService
from winter_fleet.hub.domain.operations.pause import PauseService
from winter_fleet.hub.domain.operations.promote import PromoteService
from winter_fleet.hub.domain.operations.queue import GroupService, QueueOrder, QueueService
from winter_fleet.hub.domain.operations.restart import RestartService
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository, IWriteWorkItemRepository
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.tenancy import StoreScope


def _shared(hub: HubHarness, tenant: StoreScope) -> dict[str, list[object]]:
    """Every holder of each chunk operations instance in ``tenant``, by what the instance is."""
    scope = hub.process.tenants.open(tenant).resolver
    chunks = tenant_chunk_stores(scope)
    # The services hold what they were built over privately; reading it is the only way to see it is shared.
    return {
        "chunk facts": [
            chunks.facts,
            scope.get(IReadChunkFactsRepository),
            scope.get(IReadChunkFactsRepository),
            scope.get(PromoteService)._facts,  # pyright: ignore[reportPrivateUsage]
        ],
        "chunk record": [
            chunks.record,
            scope.get(IReadChunkRecordRepository),
            scope.get(IWriteChunkRecordRepository),
            scope.get(IReadChunkRecordRepository),
            scope.get(IngestService)._record,  # pyright: ignore[reportPrivateUsage]
        ],
        "chunk lifecycle": [
            chunks.lifecycle,
            scope.get(IReadChunkLifecycleRepository),
            scope.get(IWriteChunkLifecycleRepository),
            scope.get(PauseService)._lifecycle,  # pyright: ignore[reportPrivateUsage]
        ],
        "chunk queue": [
            chunks.queue,
            scope.get(IReadChunkQueueRepository),
            scope.get(IWriteChunkQueueRepository),
            scope.get(QueueService)._queue,  # pyright: ignore[reportPrivateUsage]
            scope.get(QueueOrder)._queue,  # pyright: ignore[reportPrivateUsage]
        ],
        "work items": [
            scope.get(WorkItemStore),
            scope.get(IReadWorkItemRepository),
            scope.get(IWriteWorkItemRepository),
            scope.get(IHubItemWithdrawals),
            scope.get(IWorkItemProjectRead),
        ],
        "flow submissions": [scope.get(FlowStore), scope.get(IReadChunkFlowSubmissions)],
        "event log": [
            scope.get(EventLogService),
            scope.get(EventLogService),
            scope.get(RestartService)._events,  # pyright: ignore[reportPrivateUsage]
            scope.get(CompleteService)._events,  # pyright: ignore[reportPrivateUsage]
        ],
        "delete": [
            scope.get(DeleteService),
            scope.get(WorkItemEditService)._delete,  # pyright: ignore[reportPrivateUsage]
        ],
        "ingest": [scope.get(IngestService)],
        "promote": [scope.get(PromoteService)],
        "demote": [scope.get(DemoteService)],
        "restart": [scope.get(RestartService)],
        "pause": [scope.get(PauseService)],
        "stop": [scope.get(StopService)],
        "complete": [scope.get(CompleteService)],
        "edit": [scope.get(EditService)],
        "dependencies": [scope.get(DependencyService)],
        "queue": [scope.get(QueueService)],
        "queue order": [
            scope.get(QueueOrder),
            scope.get(QueueService)._order,  # pyright: ignore[reportPrivateUsage]
        ],
        "group": [scope.get(GroupService)],
        "work item edits": [scope.get(WorkItemEditService)],
    }


def test_the_chunk_operations_keys_share_identity_within_a_tenant_and_differ_across_tenants(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    first = StoreScope(default_tenant(hub.engine))
    second = StoreScope(add_tenant(hub.engine, "second"))
    hub.resolve_hub(OpenTenants).refresh()

    mine, theirs = _shared(hub, first), _shared(hub, second)

    for name, held in (*mine.items(), *theirs.items()):
        assert all(each is held[0] for each in held), name
    for (name, held), (_, other) in zip(mine.items(), theirs.items(), strict=True):
        assert held[0] is not other[0], name
    for tenant in (first, second):
        scope = hub.process.tenants.open(tenant).resolver
        # The event log publishes live on its own tenant's broker.
        assert scope.get(EventLogService)._publisher is scope.get(EventBroker)  # pyright: ignore[reportPrivateUsage]
