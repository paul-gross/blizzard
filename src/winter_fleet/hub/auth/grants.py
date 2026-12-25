"""Roles and grants — each tenant's roles, and the grants giving a person one across the tenant or in a project, as
facts (``bzh:facts-not-status``): the newest per ``(holder, project)`` is in force, and one with no role revokes.

Every tenant holds the :data:`BUILTIN_ROLE_VERBS` roles from its founding, and a grant is written beside every
(global) membership fact. Roles and grants are the tenant's, so the repository holds a tenant's connections; its
adapter is ``src/winter_fleet/hub/auth/internal/grant_repository.py`` (``bzh:dependency-inversion``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.permissions import ROLE_PERMISSIONS
from winter_fleet.hub.auth.reach import Grant
from winter_fleet.hub.tenancy import TenantId

#: The verbs each built-in role carries. ``admin`` carries every verb, so none is listed for it.
BUILTIN_ROLE_VERBS: dict[Role, frozenset[Permission]] = {
    Role.GUEST: ROLE_PERMISSIONS[Role.GUEST],
    Role.CONTRIBUTOR: ROLE_PERMISSIONS[Role.CONTRIBUTOR],
    Role.ADMIN: frozenset(),
}

#: ``holder_kind`` of a grant held by a person, whose ``holder_id`` is their user id.
HOLDER_USER = "user"


@domain_model
@dataclass(frozen=True)
class GrantFact:
    """One grant, change, or revocation (``role_id`` is ``None``) of ``holder_id``'s role in ``project_id`` — across
    the tenant when ``None``. ``set_by`` names who granted it as a membership fact's does."""

    holder_id: str
    project_id: str | None
    role_id: str | None
    set_at: datetime
    set_by: str


class BuiltinRoleMissing(LookupError):
    """Raised when the tenant holds no built-in role of the name asked for."""

    def __init__(self, role: Role) -> None:
        super().__init__(f"the tenant holds no built-in {role.value} role")
        self.role = role


class IReachListener(Protocol):
    """Told of every change to what a person reaches in a tenant, once it has committed."""

    def reach_changed(self, tenant: TenantId, user_id: str) -> None:
        """``user_id``'s grants in ``tenant`` changed."""
        ...


class IReadGrantRepository(Protocol):
    """One tenant's roles and grants, read."""

    def builtin_role_id(self, role: Role) -> str:
        """The id of the tenant's built-in ``role``; :class:`BuiltinRoleMissing` when it holds none."""
        ...

    def grants_of(self, holder_id: str) -> list[Grant]:
        """Every grant ``holder_id`` holds in force, each with its role, tenant-wide first and then by project."""
        ...


class IReadTenantGrants(Protocol):
    """Every tenant's grants, read outside any unit of work — how a request learns what its caller reaches."""

    def grants_of(self, tenant: TenantId, holder_id: str) -> list[Grant]:
        """Every grant ``holder_id`` holds in force in ``tenant``, as :meth:`IReadGrantRepository.grants_of`."""
        ...


class IWriteGrantRepository(IReadGrantRepository, Protocol):
    """Adds seeding the built-in roles and recording grants."""

    def seed_builtin_roles(self, *, at: datetime) -> None:
        """Write the tenant's built-in roles of :data:`BUILTIN_ROLE_VERBS` and their verbs, created at ``at``."""
        ...

    def record(self, fact: GrantFact) -> None:
        """Append ``fact``; it is in force from now on for its ``(holder, project)``."""
        ...

    def revoke_all(self, holder_id: str, *, at: datetime, by: str) -> None:
        """Revoke every grant ``holder_id`` holds in force, whatever its area."""
        ...
