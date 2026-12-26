"""An in-memory stand-in for each tenant's roles and grants
(:class:`~winter_fleet.hub.auth.grants.IWriteGrantRepository`): every tenant already holds its built-in roles, each with
a fixed id, and every grant fact recorded is kept, in order, per tenant."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.grants import BUILTIN_ROLE_VERBS, BuiltinRoleMissing, GrantFact
from winter_fleet.hub.auth.reach import TENANT, TENANT_VERBS, Builtin, Grant, Project, Tenant
from winter_fleet.hub.auth.reach import Role as TenantRole
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.tenancy import TenantId


def builtin_role_id(tenant: TenantId, role: Role) -> str:
    """The id a fake tenant's built-in ``role`` carries."""
    return f"rol_{role.value}_{tenant}"


def builtin_role(tenant: TenantId, role: Role) -> TenantRole:
    """A fake tenant's built-in ``role``, as a grant reads it."""
    verbs = TENANT_VERBS if role is Role.ADMIN else BUILTIN_ROLE_VERBS[role]
    return TenantRole(builtin_role_id(tenant, role), role.value, cast("Builtin", role.value), verbs, 1)


class FakeGrants:
    """One tenant's roles and grants, in memory."""

    def __init__(self, tenant: TenantId) -> None:
        self.tenant = tenant
        self.facts: list[GrantFact] = []
        self.seeded: list[datetime] = []

    def grants_of(self, holder_id: str) -> list[Grant]:
        newest: dict[str | None, str | None] = {}
        for fact in self.facts:
            if fact.holder_id == holder_id:
                newest[fact.project_id] = fact.role_id
        roles = {builtin_role_id(self.tenant, r): builtin_role(self.tenant, r) for r in BUILTIN_ROLE_VERBS}
        return [
            Grant(holder_id, TENANT if project is None else Project(ProjectId(project)), roles[role])
            for project, role in newest.items()
            if role is not None
        ]

    def held(self) -> dict[str, list[Grant]]:
        holders = dict.fromkeys(fact.holder_id for fact in self.facts)
        return {holder: grants for holder in holders if (grants := self.grants_of(holder))}

    def builtin_roles(self) -> dict[Role, TenantRole]:
        return {role: builtin_role(self.tenant, role) for role in BUILTIN_ROLE_VERBS}

    def seed_builtin_roles(self, *, at: datetime) -> None:
        self.seeded.append(at)

    def builtin_role_id(self, role: Role) -> str:
        if role not in BUILTIN_ROLE_VERBS:
            raise BuiltinRoleMissing(role)
        return builtin_role_id(self.tenant, role)

    def record(self, fact: GrantFact) -> None:
        self.facts.append(fact)

    def revoke_all(self, holder_id: str, *, at: datetime, by: str) -> None:
        for grant in self.grants_of(holder_id):
            project = None if isinstance(grant.area, Tenant) else grant.area.project_id
            self.record(GrantFact(holder_id, project, None, at, by))


class FakeGrantStore:
    """Every tenant's :class:`FakeGrants`, opened by tenant as ``IdentityWrites.grants`` opens them."""

    def __init__(self) -> None:
        self.tenants: dict[TenantId, FakeGrants] = {}

    def __call__(self, tenant: TenantId) -> FakeGrants:
        if tenant not in self.tenants:
            self.tenants[tenant] = FakeGrants(tenant)
        return self.tenants[tenant]
