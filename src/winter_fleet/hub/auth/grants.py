"""Roles and grants — each tenant's own roles, and the grants that give a person one of them across the tenant or in
one project, recorded as facts (``bzh:facts-not-status``).

Every tenant holds the built-in roles of :data:`BUILTIN_ROLE_VERBS` from the transaction that founds it. The newest
grant fact per ``(holder, project)`` is in force; a fact with no role revokes. A grant is written beside every
membership fact (:func:`~winter_fleet.hub.auth.memberships.record_membership`), so ``grant_facts`` names every member
while membership reads still answer from ``membership_facts``. Both tables are the tenant's, so the repository holds a
tenant's connections. The concrete adapter lives at ``src/winter_fleet/hub/auth/internal/grant_repository.py``
(``bzh:dependency-inversion``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.permissions import ROLE_PERMISSIONS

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


@domain_model
@dataclass(frozen=True)
class Grant:
    """A grant in force: ``holder_id`` holds ``role_id`` in ``project_id``, or across the tenant when ``None``."""

    holder_id: str
    project_id: str | None
    role_id: str


class BuiltinRoleMissing(LookupError):
    """Raised when the tenant holds no built-in role of the name asked for."""

    def __init__(self, role: Role) -> None:
        super().__init__(f"the tenant holds no built-in {role.value} role")
        self.role = role


class IReadGrantRepository(Protocol):
    """One tenant's roles and grants, read."""

    def builtin_roles(self) -> dict[Role, str]:
        """The id of each built-in role the tenant holds."""
        ...

    def grants_of(self, holder_id: str) -> list[Grant]:
        """Every grant ``holder_id`` holds in force, tenant-wide first and then by project."""
        ...


class IWriteGrantRepository(IReadGrantRepository, Protocol):
    """Adds seeding the built-in roles and recording grants."""

    def seed_builtin_roles(self, *, at: datetime) -> None:
        """Write the tenant's built-in roles of :data:`BUILTIN_ROLE_VERBS` and their verbs, created at ``at``."""
        ...

    def builtin_role_id(self, role: Role) -> str:
        """The id of the tenant's built-in ``role``; :class:`BuiltinRoleMissing` when it holds none."""
        ...

    def record(self, fact: GrantFact) -> None:
        """Append ``fact``; it is in force from now on for its ``(holder, project)``."""
        ...

    def revoke_all(self, holder_id: str, *, at: datetime, by: str) -> None:
        """Revoke every grant ``holder_id`` holds in force, whatever its area."""
        ...
