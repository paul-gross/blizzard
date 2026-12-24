"""An in-memory stand-in for each tenant's roles and grants (:class:`~winter_fleet.hub.auth.grants.IWriteGrantRepository`),
for an identity unit of work a unit test fakes: every tenant already holds its built-in roles, each with a fixed id,
and every grant fact recorded is kept, in order, per tenant."""

from __future__ import annotations

from datetime import datetime

from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.grants import BUILTIN_ROLE_VERBS, BuiltinRoleMissing, Grant, GrantFact
from winter_fleet.hub.tenancy import TenantId


def builtin_role_id(tenant: TenantId, role: Role) -> str:
    """The id a fake tenant's built-in ``role`` carries."""
    return f"role_{role.value}_{tenant}"


class FakeGrants:
    """One tenant's roles and grants, in memory."""

    def __init__(self, tenant: TenantId) -> None:
        self.tenant = tenant
        self.facts: list[GrantFact] = []
        self.seeded: list[datetime] = []

    def builtin_roles(self) -> dict[Role, str]:
        return {role: builtin_role_id(self.tenant, role) for role in BUILTIN_ROLE_VERBS}

    def grants_of(self, holder_id: str) -> list[Grant]:
        newest: dict[str | None, str | None] = {}
        for fact in self.facts:
            if fact.holder_id == holder_id:
                newest[fact.project_id] = fact.role_id
        return [Grant(holder_id, project, role) for project, role in newest.items() if role is not None]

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
            self.record(GrantFact(holder_id, grant.project_id, None, at, by))


class FakeGrantStore:
    """Every tenant's :class:`FakeGrants`, opened by tenant as ``IdentityWrites.grants`` opens them."""

    def __init__(self) -> None:
        self.tenants: dict[TenantId, FakeGrants] = {}

    def __call__(self, tenant: TenantId) -> FakeGrants:
        if tenant not in self.tenants:
            self.tenants[tenant] = FakeGrants(tenant)
        return self.tenants[tenant]
