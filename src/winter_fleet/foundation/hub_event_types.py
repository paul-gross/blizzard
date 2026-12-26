"""The hub's SSE frame kinds and the causes a frame names."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from winter_fleet.foundation.component_name import ComponentNamed


class HubEventType(StrEnum):
    """Every hub SSE frame kind — the ``event:`` name a frame carries."""

    CHUNK_CHANGED = "chunk-changed"
    QUESTION_ASKED = "question-asked"
    QUESTION_ANSWERED = "question-answered"
    DECISION_OPENED = "decision-opened"
    DECISION_RESOLVED = "decision-resolved"
    QUEUE_CHANGED = "queue-changed"
    RUNNER_CHANGED = "runner-changed"
    HOST_CHANGED = "host-changed"
    FLOW_CHANGED = "flow-changed"
    GARDEN_CHANGED = "garden-changed"
    EVENT_LOGGED = "event-logged"


#: The frame types that have a durable activity row of their own type.
ActivityHubEventType = Literal["chunk-changed", "event-logged", "runner-changed"]

#: The causes backed by a durable chunk fact: all but ``edited``, which records none.
ActivityChunkChangeCause = Literal[
    "minted",
    "promoted",
    "demoted",
    "grouped",
    "claimed",
    "node-completed",
    "migrated",
    "decision-submitted",
    "decision-resolved",
    "question-asked",
    "question-answered",
    "escalated",
    "requeued",
    "restarted",
    "detached",
    "released",
    "paused",
    "resumed",
    "stopped",
    "completed",
    "hub-advanced",
    "deleted",
]

#: What fact family drove a ``chunk-changed`` frame. ``edited`` is the one cause with no durable fact behind it.
ChunkChangeCause = Literal[ActivityChunkChangeCause, "edited"]

#: The runner kinds backed by a durable pause fact.
ActivityRunnerChangeKind = Literal[
    "paused",
    "resumed",
    "locally-paused",
    "locally-resumed",
]

#: What a ``runner-changed`` frame reports.
RunnerChangeKind = Literal[
    ActivityRunnerChangeKind,
    "added",
    "registered",
    "heartbeat",
    "external-usage",
    "retired",
    "reinstated",
    "token-revoked",
]

#: What a ``host-changed`` frame reports.
HostChangeKind = Literal[
    "added",
    "reported",
    "adopted",
    "moved",
    "released",
    "token-enrolled",
    "token-revoked",
    "retired",
]

#: What a ``garden-changed`` frame reports: which gardening record a write changed, and how. A garden run is a chunk,
#: so its start and end, and the findings and proposals it delivers, ride ``chunk-changed``; ``proposal-filed`` is an
#: operator's filing.
GardenChangeKind = Literal[
    "cadence-created",
    "cadence-edited",
    "cadence-retired",
    "cadence-enabled",
    "scope-created",
    "scope-edited",
    "scope-retired",
    "scope-enabled",
    "routine-created",
    "routine-edited",
    "routine-retired",
    "routine-enabled",
    "proposal-filed",
    "proposal-edited",
    "proposal-passed",
    "proposal-accepted",
]


#: What a ``flow-changed`` frame reports: the kind of the flow fact written, one frame per fact.
class FlowChangeKind(ComponentNamed, StrEnum):
    """What one entry of a flow's record says happened."""

    __component_name__ = "FlowFactKind"

    SUBMITTED = "submitted"
    TURN_STARTED = "turn-started"
    TURN_ENDED = "turn-ended"
    LANDED = "landed"
    WITHDRAWN = "withdrawn"
