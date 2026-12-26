"""The built-in ``hub`` work source — reads items from the hub's own store,
with no configured record or credential."""

from __future__ import annotations

from collections.abc import Collection

from winter_fleet.foundation.work_items import WorkItemPriority
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.accountability.model import Actor
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryTrace
from winter_fleet.hub.domain.chunk.model import HubWorkItem, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkCloser, WorkItemGoneError
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.model import Urgency
from winter_fleet.hub.domain.work_items.editing import CreatedWorkItem, WithdrawnWorkItem, WorkItemEditService
from winter_fleet.hub.domain.work_items.model import WorkItemEdit
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.work_sources.editor import IWorkEditor, WorkItemRefUnknownError
from winter_fleet.hub.work_sources.hub_items import HubItemSource
from winter_fleet.hub.work_sources.source import IWorkSource, IWorkSourceBatchReader


class HubWorkSource(HubItemSource):
    """:class:`~winter_fleet.hub.work_sources.hub_items.HubItemSource` with its writes — the built-in
    binding seated outside the configured-entry walk (``bzh:dependency-injection``).
    Implements ``IWorkEditor`` and ``IWorkCloser`` too,
    both delegating their writes to ``edits``, the domain-layer write half."""

    def __init__(
        self,
        items: IReadWorkItemRepository,
        edits: WorkItemEditService,
        users: IReadUserRepository,
        resolution: GardenProposalDeliveryResolution,
    ) -> None:
        super().__init__(items, users)
        self._edits = edits
        self._resolution = resolution

    # -- IWorkCloser -----------------------------------------------------------

    def close(self, pointer: WorkRef, *, trace: DeliveryTrace | None) -> None:
        """Deliver the item and resolve its garden-proposal findings; raise
        :class:`WorkItemGoneError` when the item does not exist."""
        item = self._items.get(pointer.source, pointer.ref)
        if item is None:
            raise WorkItemGoneError(f"no {RESERVED_HUB_SOURCE_NAME}:{pointer.ref} work item exists")
        self._edits.deliver(item)
        self._resolution.resolve_for_item(pointer, label=self.label(pointer))

    # -- IWorkEditor -------------------------------------------------------------

    def list(self, *, limit: int = 200, projects: Collection[str] | None = None) -> list[HubWorkItem]:
        return self._items.list(RESERVED_HUB_SOURCE_NAME, limit=limit, projects=projects)

    def get(self, pointer: WorkRef) -> HubWorkItem:
        return self._resolve(pointer)

    def create(
        self,
        *,
        title: str,
        body: str,
        author: WorkItemAuthor,
        stated_priority: WorkItemPriority | None,
        graph: Graph,
        project_id: ProjectId,
        by: Actor,
        urgency: Urgency | None = None,
    ) -> CreatedWorkItem:
        return self._edits.create(
            source=RESERVED_HUB_SOURCE_NAME,
            title=title,
            body=body,
            author=author,
            stated_priority=stated_priority,
            graph=graph,
            project_id=project_id,
            by=by,
            urgency=urgency,
        )

    def edit(self, pointer: WorkRef, edit: WorkItemEdit, *, by: Actor) -> HubWorkItem:
        item = self._resolve(pointer)
        return self._edits.edit(item, edit, by=by)

    def withdraw(self, pointer: WorkRef, *, by: Actor) -> WithdrawnWorkItem:
        item = self._resolve(pointer)
        return self._edits.withdraw(item, by=by)

    def _resolve(self, pointer: WorkRef) -> HubWorkItem:
        item = self._items.get(pointer.source, pointer.ref)
        if item is None:
            raise WorkItemRefUnknownError(pointer)
        return item


_work_source_conforms: type[IWorkSource] = HubWorkSource


_work_batch_reader_conforms: type[IWorkSourceBatchReader] = HubWorkSource


_work_editor_conforms: type[IWorkEditor] = HubWorkSource


_work_closer_conforms: type[IWorkCloser] = HubWorkSource
