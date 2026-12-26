"""The write-half work-source seam's editor capability — full item CRUD."""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol

from winter_fleet.foundation.work_items import WorkItemPriority
from winter_fleet.hub.domain.accountability.model import Actor
from winter_fleet.hub.domain.chunk.model import HubWorkItem, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.model import Urgency
from winter_fleet.hub.domain.work_items.editing import CreatedWorkItem, WithdrawnWorkItem
from winter_fleet.hub.domain.work_items.model import WorkItemEdit


class WorkItemRefUnknownError(Exception):
    """A pointer named a ``ref`` this source never allocated."""

    def __init__(self, pointer: WorkRef) -> None:
        super().__init__(f"no {pointer.source}:{pointer.ref} work item exists")
        self.pointer = pointer


class IWorkEditor(Protocol):
    """One work-source binding's full item surface — browsing plus the three write verbs."""

    def list(self, *, limit: int = 200, projects: Collection[str] | None = None) -> list[HubWorkItem]:
        """Up to ``limit`` items at this source, newest first, open and closed alike — only ``projects``' when
        named."""
        ...

    def get(self, pointer: WorkRef) -> HubWorkItem:
        """One item by its pointer, open or closed.

        Raises :class:`WorkItemRefUnknownError` for an unallocated ``ref``."""
        ...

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
        """Allocate a fresh item at this source, open, and mint its resting chunk into
        ``project_id``, pinned to ``graph``, carrying ``urgency`` — the live urgency the caller states — or else the
        tenant's default, in the same transaction, attributed to ``by``. Raises
        :class:`~winter_fleet.hub.domain.chunk.ingest.IngestConflict` on an out-of-band pre-empt."""
        ...

    def edit(self, pointer: WorkRef, edit: WorkItemEdit, *, by: Actor) -> HubWorkItem:
        """Resolve ``edit``'s sentinel-tagged fields against the record ``pointer`` names
        and replace them in place, stamping ``edited_at``. An edit that changes nothing writes nothing.

        Raises :class:`WorkItemRefUnknownError` for an unallocated ``ref``; refused for an item that already
        carries a closure."""
        ...

    def withdraw(self, pointer: WorkRef, *, by: Actor) -> WithdrawnWorkItem:
        """Close ``pointer`` as withdrawn, attributed to ``by``. Raises
        :class:`WorkItemRefUnknownError` for an unallocated ``ref``; refused for an
        already-closed item and while a live chunk still holds the pointer — else names the
        unacquired holder chunk deleted along the way, if any."""
        ...
