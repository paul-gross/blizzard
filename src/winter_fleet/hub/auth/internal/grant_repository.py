"""SQLAlchemy adapter for the grant repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain sees only
:mod:`winter_fleet.hub.auth.grants`' shapes. ``roles``, ``role_verbs`` and ``grant_facts`` are the tenant's, so this
adapter holds one tenant's connections; within an identity unit of work they are pinned to its transaction."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Connection, func

from winter_fleet.auth_core import Permission
from winter_fleet.auth_core import Role as BuiltinRole
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.auth.grants import (
    BUILTIN_ROLE_VERBS,
    HOLDER_USER,
    BuiltinRoleMissing,
    GrantFact,
    IReadTenantGrants,
    IWriteGrantRepository,
)
from winter_fleet.hub.auth.reach import TENANT, TENANT_VERBS, Grant, Project, Role, Tenant
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId

_roles = s.roles
_facts = s.grant_facts
_verbs = s.role_verbs

#: The verb values this hub knows; a stored one it does not is no verb it can check.
_KNOWN_VERBS = frozenset(p.value for p in Permission)


def _area_order(grant: Grant) -> tuple[bool, str]:
    return (not isinstance(grant.area, Tenant), "" if isinstance(grant.area, Tenant) else grant.area.project_id)


class GrantRepository:
    """Read-write roles and grants adapter over one tenant's connections."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads ----------------------------------------------------------

    def grants_of(self, holder_id: str) -> list[Grant]:
        with self._store.read("grants_of") as conn:
            rows = conn.execute(
                self._store.select(_facts, _facts.c.project_id, _facts.c.role_id)
                .where(_facts.c.holder_kind == HOLDER_USER, _facts.c.holder_id == holder_id)
                .order_by(_facts.c.id)
            ).all()
            newest: dict[str | None, str | None] = {}
            for row in rows:
                newest[row.project_id] = row.role_id
            in_force = {project: role for project, role in newest.items() if role is not None}
            roles = self._roles(conn, set(in_force.values()))
        grants = [
            Grant(holder_id, TENANT if project is None else Project(ProjectId(project)), roles[role_id])
            for project, role_id in in_force.items()
        ]
        return sorted(grants, key=_area_order)

    def held(self) -> dict[str, list[Grant]]:
        with self._store.read("held_grants") as conn:
            newest = (
                self._store.select(_facts, func.max(_facts.c.id))
                .where(_facts.c.holder_kind == HOLDER_USER)
                .group_by(_facts.c.holder_id, _facts.c.project_id)
            )
            rows = conn.execute(
                self._store.select(_facts, _facts.c.holder_id, _facts.c.project_id, _facts.c.role_id).where(
                    _facts.c.id.in_(newest), _facts.c.role_id.is_not(None)
                )
            ).all()
            roles = self._roles(conn, {row.role_id for row in rows})
        held: dict[str, list[Grant]] = {}
        for row in rows:
            area = TENANT if row.project_id is None else Project(ProjectId(row.project_id))
            held.setdefault(row.holder_id, []).append(Grant(row.holder_id, area, roles[row.role_id]))
        return {holder: sorted(grants, key=_area_order) for holder, grants in held.items()}

    def builtin_roles(self) -> dict[BuiltinRole, Role]:
        with self._store.read("builtin_roles") as conn:
            ids = conn.execute(self._store.select(_roles, _roles.c.role_id).where(_roles.c.builtin.is_not(None)))
            roles = self._roles(conn, set(ids.scalars()))
        return {BuiltinRole(role.builtin): role for role in roles.values() if role.builtin is not None}

    def _roles(self, conn: Connection, role_ids: set[str]) -> dict[str, Role]:
        if not role_ids:
            return {}
        rows = conn.execute(
            self._store.select(_roles, _roles.c.role_id, _roles.c.name, _roles.c.builtin, _roles.c.revision).where(
                _roles.c.role_id.in_(sorted(role_ids))
            )
        ).all()
        verb_rows = conn.execute(
            self._store.select(_verbs, _verbs.c.role_id, _verbs.c.verb).where(_verbs.c.role_id.in_(sorted(role_ids)))
        ).all()
        verbs: dict[str, set[Permission]] = {}
        for row in verb_rows:
            if row.verb in _KNOWN_VERBS:
                verbs.setdefault(row.role_id, set()).add(Permission(row.verb))
        return {
            row.role_id: Role(
                role_id=row.role_id,
                name=row.name,
                builtin=row.builtin,
                verbs=TENANT_VERBS if row.builtin == BuiltinRole.ADMIN.value else frozenset(verbs.get(row.role_id, ())),
                revision=row.revision,
            )
            for row in rows
        }

    # --- writes -----------------------------------------------------------

    def seed_builtin_roles(self, *, at: datetime) -> None:
        with self._store.write("seed_builtin_roles") as conn:
            for role, verbs in BUILTIN_ROLE_VERBS.items():
                role_id = Id.mint_at(IdPrefix.ROLE, at).value
                conn.execute(
                    self._store.insert(_roles).values(
                        role_id=role_id, name=role.value, builtin=role.value, revision=1, created_at=at
                    )
                )
                if verbs:
                    conn.execute(
                        self._store.insert(s.role_verbs),
                        [{"role_id": role_id, "verb": verb.value} for verb in sorted(verbs)],
                    )

    def builtin_role_id(self, role: BuiltinRole) -> str:
        with self._store.read("builtin_role_id") as conn:
            role_id = conn.execute(
                self._store.select(_roles, _roles.c.role_id).where(_roles.c.builtin == role.value)
            ).scalar_one_or_none()
        if role_id is None:
            raise BuiltinRoleMissing(role)
        return role_id

    def record(self, fact: GrantFact) -> None:
        with self._store.write("record_grant") as conn:
            conn.execute(
                self._store.insert(_facts).values(
                    holder_kind=HOLDER_USER,
                    holder_id=fact.holder_id,
                    project_id=fact.project_id,
                    role_id=fact.role_id,
                    set_at=fact.set_at,
                    set_by=fact.set_by,
                )
            )

    def revoke_all(self, holder_id: str, *, at: datetime, by: str) -> None:
        for grant in self.grants_of(holder_id):
            project = None if isinstance(grant.area, Tenant) else grant.area.project_id
            self.record(GrantFact(holder_id, project, None, at, by))


class TenantGrants:
    """Every tenant's grants, each read over that tenant's own connections."""

    def __init__(self, store: HubStoreConnections) -> None:
        self._store = store

    def grants_of(self, tenant: TenantId, holder_id: str) -> list[Grant]:
        return self._of(tenant).grants_of(holder_id)

    def held(self, tenant: TenantId) -> dict[str, list[Grant]]:
        return self._of(tenant).held()

    def builtin_roles(self, tenant: TenantId) -> dict[BuiltinRole, Role]:
        return self._of(tenant).builtin_roles()

    def _of(self, tenant: TenantId) -> GrantRepository:
        return GrantRepository(self._store.scoped(StoreScope(tenant)))


_grant_repository_conforms: type[IWriteGrantRepository] = GrantRepository
_tenant_grants_conforms: type[IReadTenantGrants] = TenantGrants
