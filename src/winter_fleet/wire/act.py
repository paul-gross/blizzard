"""The acts wire shapes — who did what, as ``GET /api/chunks/{chunk_id}/acts`` lists it."""

from __future__ import annotations

from typing import Annotated

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class SubjectRef(WireModel):
    """The record an act changed. ``name`` is its name as it was then — its id, for a record with no name."""

    kind: str
    id: str
    name: str


class PersonRef(WireModel):
    """A person, by their user id and current username."""

    user_id: str
    name: str


class IdentityRef(WireModel):
    """An automation identity, and its name as it was when it acted."""

    identity_id: str
    name: str


class ActView(WireModel):
    """One act. ``kind`` is ``<record>.<act>``, and ``verb`` the permission it was made under — ``null`` for a member's
    own thing. ``person`` is ``null`` when a runner acted and named nobody. ``via`` says how the caller came:
    ``session`` or ``runner``. A runner's ``via_name`` is ``null`` to a caller without ``fleet:view`` across the
    tenant."""

    act_id: str
    at: str
    kind: str
    verb: Annotated[Permission | Unrecognized, OPEN] | None = None
    subject: SubjectRef
    person: PersonRef | None = None
    identity: IdentityRef | None = None
    via: str
    via_name: str | None = None


class ActPageView(WireModel):
    """A page of acts, newest first — ``next_cursor`` is ``None`` exactly when this page is the last one."""

    entries: list[ActView] = []
    next_cursor: str | None = None
