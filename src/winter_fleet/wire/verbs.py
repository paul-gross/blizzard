"""``GET /api/verbs`` wire models — every tenant verb, what it allows, and where it can be held."""

from __future__ import annotations

from typing import Annotated

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.foundation.verb_area import VerbArea
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class VerbView(WireModel):
    """One tenant verb: ``held_in`` is ``project`` when it can be held in a project as well as across the tenant, and
    ``tenant`` when it counts only held tenant-wide."""

    verb: Annotated[Permission | Unrecognized, OPEN]
    help: str
    held_in: Annotated[VerbArea | Unrecognized, OPEN]
