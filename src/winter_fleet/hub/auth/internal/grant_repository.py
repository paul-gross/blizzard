"""SQLAlchemy adapter for the grant repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain sees only
:mod:`winter_fleet.hub.auth.grants`' shapes. ``roles``, ``role_verbs`` and ``grant_facts`` are the tenant's, so this
adapter holds one tenant's connections; within an identity unit of work they are pinned to its transaction."""

from __future__ import annotations

from datetime import datetime

from winter_fleet.auth_core import Role
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.auth.grants import (
    BUILTIN_ROLE_VERBS,
    HOLDER_USER,
    BuiltinRoleMissing,
    Grant,
    GrantFact,
    IWriteGrantRepository,
)
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedConnections

_roles = s.roles
_facts = s.grant_facts


class GrantRepository:
    """Read-write roles and grants adapter over one tenant's connections."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads ----------------------------------------------------------

    def builtin_roles(self) -> dict[Role, str]:
        with self._store.read("builtin_roles") as conn:
            rows = conn.execute(
                self._store.select(_roles, _roles.c.builtin, _roles.c.role_id).where(_roles.c.builtin.is_not(None))
            ).all()
        return {Role(row.builtin): row.role_id for row in rows}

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
        in_force = [Grant(holder_id, project, role) for project, role in newest.items() if role is not None]
        return sorted(in_force, key=lambda g: (g.project_id is not None, g.project_id or ""))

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

    def builtin_role_id(self, role: Role) -> str:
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
            self.record(GrantFact(holder_id, grant.project_id, None, at, by))


_grant_repository_conforms: type[IWriteGrantRepository] = GrantRepository
