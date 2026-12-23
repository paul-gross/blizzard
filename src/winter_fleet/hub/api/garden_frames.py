"""The ``garden-changed`` frames a gardening write publishes once it committed — a cadence, scope, or routine's create,
edit, retire, or enable, through its own route, a config apply, or an urgency retire clearing the urgency it named. A
write that changed nothing publishes nothing."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from winter_fleet.foundation.hub_event_types import GardenChangeKind
from winter_fleet.hub.domain.cadence.model import Cadence
from winter_fleet.hub.domain.config.apply import PlannedWrite
from winter_fleet.hub.domain.config.changes import ChangeOp, RecordKind
from winter_fleet.hub.domain.garden.routines import Routine
from winter_fleet.hub.domain.garden.scopes import Scope
from winter_fleet.hub.domain.urgency.ports import ClearedReference
from winter_fleet.hub.events.broker import EventBroker

#: The kind each committed change op of each record publishes; a replace rewrites the record, so it reads as an edit.
_APPLIED: dict[type, dict[ChangeOp, GardenChangeKind]] = {
    Cadence: {
        ChangeOp.CREATE: "cadence-created",
        ChangeOp.EDIT: "cadence-edited",
        ChangeOp.REPLACE: "cadence-edited",
        ChangeOp.RETIRE: "cadence-retired",
        ChangeOp.ENABLE: "cadence-enabled",
    },
    Scope: {
        ChangeOp.CREATE: "scope-created",
        ChangeOp.EDIT: "scope-edited",
        ChangeOp.REPLACE: "scope-edited",
        ChangeOp.RETIRE: "scope-retired",
        ChangeOp.ENABLE: "scope-enabled",
    },
    Routine: {
        ChangeOp.CREATE: "routine-created",
        ChangeOp.EDIT: "routine-edited",
        ChangeOp.REPLACE: "routine-edited",
        ChangeOp.RETIRE: "routine-retired",
        ChangeOp.ENABLE: "routine-enabled",
    },
}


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


def publish_applied(events: EventBroker, committed: Iterable[PlannedWrite], *, by: str) -> None:
    """Publish one frame per cadence, scope, or routine write a config apply committed, in write order; an apply
    writes no record it leaves unchanged, so an unchanged record publishes nothing."""
    for write in committed:
        record = write.record
        kinds = _APPLIED.get(type(record))
        if kinds is None:
            continue
        assert isinstance(record, Cadence | Scope | Routine)
        subject = (
            record.cadence_id
            if isinstance(record, Cadence)
            else (record.slug if isinstance(record, Scope) else record.routine_id)
        )
        events.publish_garden_changed(subject, kind=kinds[write.change.op], project_id=record.project_id, by=by)


#: The kind a retire's clearing of an urgency reference publishes for each record kind it edits.
_CLEARED: dict[RecordKind, GardenChangeKind] = {
    RecordKind.CADENCE: "cadence-edited",
    RecordKind.ROUTINE: "routine-edited",
}


def publish_cleared(events: EventBroker, cleared: Iterable[ClearedReference], *, by: str) -> None:
    """Publish one edit frame per cadence or routine an urgency retire cleared its reference from."""
    for record in cleared:
        kind = _CLEARED.get(record.kind)
        if kind is not None:
            events.publish_garden_changed(record.record_id, kind=kind, project_id=record.project_id, by=by)
