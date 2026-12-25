"""What a subscriber who does not see the whole tenant is sent of its stream."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from winter_fleet.foundation.events.broker import Event, EventBroker, TenantOnly
from winter_fleet.foundation.events.stream import Cursor
from winter_fleet.foundation.roles import collaborator
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.wire.sse import SSE_FRAME_MODELS

#: The payload fields withheld: they name a runner, or number a row among every project's.
_WITHHELD: tuple[str, ...] = ("runner_id", "runner_name", "key")


@collaborator
@dataclass(frozen=True)
class NarrowedView:
    """The events touching any project of ``shown``, each under its random cursor, naming no runner and no row."""

    shown: frozenset[ProjectId]

    def resume(self, cursor: Cursor, broker: EventBroker) -> Cursor:
        """A number is an id the ring does not know, whichever it is: how it was answered would count the tenant's
        events."""
        return cursor.by_cursor(broker) or replace(cursor, last_event_id=0, readable=False)

    async def admits(self, event: Event) -> bool:
        return not isinstance(event.touches, TenantOnly) and not event.touches.isdisjoint(self.shown)

    def framed(self, event: Event) -> str:
        payload = SSE_FRAME_MODELS[event.type].model_validate_json(event.data)
        withheld = {name: None for name in _WITHHELD if name in type(payload).model_fields}
        data = json.dumps(payload.model_copy(update=withheld).to_payload())
        return f"id: {event.cursor}\nevent: {event.type}\ndata: {data}\n\n"
