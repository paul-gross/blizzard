"""The HTTP headers a client sends the hub beside a request's body."""

from __future__ import annotations

from typing import Final

#: The door a configured write arrives through, which the hub records with the change.
DOOR_HEADER: Final = "X-Winter-Door"
#: The door header's deprecated spelling, which a client of an earlier release sends.
LEGACY_DOOR_HEADER: Final = "X-Blizzard-Door"
