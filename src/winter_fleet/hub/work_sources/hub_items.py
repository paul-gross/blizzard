"""The read half of the built-in ``hub`` work source — the hub's own ``work_items``, over whichever item reads it is
handed: a tenant's shared ones, or a request's narrowed ones."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.work_items.model import is_readable
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.work_sources.source import (
    IWorkSource,
    IWorkSourceBatchReader,
    WorkItem,
    WorkSourceError,
    resolve_author_view,
)


class HubItemSource:
    """Vendor-native reader over the hub's own ``work_items`` table."""

    def __init__(self, items: IReadWorkItemRepository, users: IReadUserRepository) -> None:
        self._items = items
        self._users = users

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


_work_source_conforms: type[IWorkSource] = HubItemSource


_work_batch_reader_conforms: type[IWorkSourceBatchReader] = HubItemSource
