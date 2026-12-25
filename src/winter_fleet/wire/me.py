"""``GET /api/me`` wire models — the resolved identity and the tenants it can enter."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.foundation.verb_area import VerbArea
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class MeTenant(BaseModel):
    """One tenant the caller holds a membership in: its id (the value an
    ``X-Winter-Tenant`` header names), its name, the tenant-wide grant's role — ``pending`` without one — and every
    permission the caller holds across it."""

    tenant_id: str
    name: str
    role: Annotated[Role | Unrecognized, OPEN]
    permissions: list[Annotated[Permission | Unrecognized, OPEN]]


class AreaRef(WireModel):
    """Where a grant counts: the whole tenant (``kind`` ``tenant``), or one project of it, named by ``project_id``."""

    kind: Annotated[VerbArea | Unrecognized, OPEN]
    project_id: str | None


class RoleRef(WireModel):
    """The role a grant gives."""

    role_id: str
    name: str


class GrantRef(WireModel):
    """One grant the caller holds in the resolved tenant: the role it gives, in its area."""

    area: AreaRef
    role: RoleRef


class ReachView(WireModel):
    """The verbs the caller holds across the resolved tenant, and those each project adds, keyed by project id. A
    verb held across the tenant counts in every project too; one that acts only on what the tenant owns counts only
    across it."""

    tenant: list[Annotated[Permission | Unrecognized, OPEN]]
    projects: dict[str, list[Annotated[Permission | Unrecognized, OPEN]]]


class MeResponse(WireModel):
    """The resolved identity's wire view. ``role`` and ``permissions`` describe the tenant-wide grant in the tenant
    the request resolves — the one ``X-Winter-Tenant`` names among ``tenants``, else the caller's only membership;
    ``role`` is ``pending`` for a member holding no tenant-wide grant. When the request resolves no tenant ``role`` is
    null, ``permissions`` holds only the hub-level permissions of a hub administrator, and ``grants`` and ``reach``
    are empty."""

    user_id: str
    username: str
    display_name: str
    role: Annotated[Role | Unrecognized, OPEN] | None
    permissions: list[Annotated[Permission | Unrecognized, OPEN]]
    #: Every role the role-assignment API may grant.
    assignable_roles: list[Annotated[Role | Unrecognized, OPEN]] = []
    #: Every open tenant the caller holds a membership in, ordered by id.
    tenants: list[MeTenant] = []
    #: Whether the caller is a hub administrator.
    hub_admin: bool = False
    #: The hub's own ``public_url``, without credentials — the address a client reaches it at. ``None`` when unset.
    public_url: str | None = None
    #: Every grant the caller holds in the resolved tenant, the tenant-wide one first.
    grants: list[GrantRef] = []
    #: What those grants reach.
    reach: ReachView = ReachView(tenant=[], projects={})
    #: Whether people sign in to this hub; ``false`` under ``auth.mode = "none"``, where every caller is the operator.
    sign_in: bool = True
