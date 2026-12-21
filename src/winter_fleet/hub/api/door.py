"""The door a configured write arrived through, read from ``X-Winter-Door`` — or from its deprecated spelling
``X-Blizzard-Door``, which a client of an earlier release sends.

Only the doors a client really is — ``cli`` and ``board`` — are honoured. ``apply`` and
``migration`` are set server-side, never by a caller, so they and every absent or unknown
value record ``api``."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header

from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.wire.headers import DOOR_HEADER, LEGACY_DOOR_HEADER


def request_door(raw: str | None) -> Door:
    return Door.claimed((raw or "").strip().lower())


def request_door_of(
    x_winter_door: Annotated[str | None, Header(alias=DOOR_HEADER.lower())] = None,
    x_blizzard_door: Annotated[str | None, Header(alias=LEGACY_DOOR_HEADER.lower(), deprecated=True)] = None,
) -> Door:
    """A dependency: the door the request's ``X-Winter-Door`` header names, else its ``X-Blizzard-Door``. A door only
    labels the change it records, so a pair that disagrees takes the Winter one rather than refusing the write."""
    return request_door(x_blizzard_door if x_winter_door is None else x_winter_door)


def change_context(identity: ResolvedIdentity, door: Door) -> ChangeContext:
    """Who is writing — the authenticated identity, never a body field — and through which door."""
    return ChangeContext(actor=identity.user_id, door=door)


RequestDoor = Annotated[Door, Depends(request_door_of)]
