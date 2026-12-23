"""The ``garden-changed`` frames a gardening write publishes once it committed — a cadence, scope, or routine's create,
edit, retire, or enable. A write that changed nothing publishes nothing."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.foundation.hub_event_types import GardenChangeKind
from winter_fleet.hub.events.broker import EventBroker


class GardenRecord(Protocol):
    """What a configured gardening record shows a frame: its project, its revision, and its brake."""

    @property
    def project_id(self) -> str: ...

    @property
    def revision(self) -> int: ...

    @property
    def retired(self) -> bool: ...


def wrote(before: GardenRecord, after: GardenRecord) -> bool:
    """Whether a write moved ``before`` to ``after`` — a no-op leaves the revision and the brake as they were."""
    return before.revision != after.revision or before.retired != after.retired


def publish_written(
    events: EventBroker,
    subject_id: str,
    before: GardenRecord,
    after: GardenRecord,
    *,
    kind: GardenChangeKind,
    by: str | None,
) -> None:
    """Publish ``kind`` for ``subject_id`` when the write moved the record; a no-op publishes nothing."""
    if wrote(before, after):
        events.publish_garden_changed(subject_id, kind=kind, project_id=after.project_id, by=by)
