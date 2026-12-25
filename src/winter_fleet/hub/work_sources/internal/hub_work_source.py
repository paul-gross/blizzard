"""The built-in ``hub`` work source — reads items from the hub's own store,
with no configured record or credential."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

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
from winter_fleet.hub.domain.work_items.model import WorkItemEdit, is_readable
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.work_sources.editor import IWorkEditor, WorkItemRefUnknownError
from winter_fleet.hub.work_sources.source import (
    IWorkSource,
    IWorkSourceBatchReader,
    WorkItem,
    WorkSourceError,
    resolve_author_view,
)


class HubWorkSource:
    """Vendor-native reader over the hub's own ``work_items`` table — the built-in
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
        self._items = items
        self._edits = edits
        self._users = users
        self._resolution = resolution

    def parse(self, token: str) -> WorkRef | None:
        """``hub:<n>`` only — the reserved name admits no ``#`` form and no URL form,
        since a hub-owned item has no forge issue to link."""
        prefix, sep, ref = token.partition(":")
        if sep and prefix == RESERVED_HUB_SOURCE_NAME and ref.isdigit():
            return WorkRef(source=RESERVED_HUB_SOURCE_NAME, ref=ref)
        return None

    def fetch(self, pointer: WorkRef) -> WorkItem:
        """Read the table fresh — no cache to invalidate, so an edit to an open item is
        visible on the next call. An unknown or withdrawn ref is unresolvable."""
        item = self._items.get(pointer.source, pointer.ref)
        if item is None or not is_readable(item):
            raise WorkSourceError(f"no open {RESERVED_HUB_SOURCE_NAME}:{pointer.ref} work item exists")
        return WorkItem(
            body=item.body,
            title=item.title,
            comments=[],
            author=resolve_author_view(item.author, self._users),
            stated_priority=item.stated_priority,
        )

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        """:meth:`fetch` over every pointer in one store read and one author read. A hub item carries no comments, so
        ``include_comments`` changes nothing."""
        found = self._items.get_many(pointers)
        users = self._users.get_many(sorted({i.author.user_id for i in found.values() if i.author.user_id is not None}))
        result: dict[WorkRef, WorkItem | WorkSourceError] = {}
        for pointer in pointers:
            item = found.get(pointer)
            if item is None or not is_readable(item):
                result[pointer] = WorkSourceError(f"no open {RESERVED_HUB_SOURCE_NAME}:{pointer.ref} work item exists")
                continue
            result[pointer] = WorkItem(
                body=item.body,
                title=item.title,
                comments=[],
                author=resolve_author_view(item.author, users),
                stated_priority=item.stated_priority,
            )
        return result

    def label(self, pointer: WorkRef) -> str:
        return f"{RESERVED_HUB_SOURCE_NAME}:{pointer.ref}"

    def web_url(self, pointer: WorkRef, *, live_holder: str | None) -> str | None:
        """The board's own chunk deep link — relative, since the hub declares no public
        origin. ``None`` when ``live_holder`` is ``None``."""
        return f"/board/chunk/{live_holder}" if live_holder is not None else None

    def forge_reference(self, pointer: WorkRef) -> str | None:
        """The built-in source lives on no forge, so there is nothing to cross-link."""
        return None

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
