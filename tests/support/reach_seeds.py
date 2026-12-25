"""Seeds for testing the one gate: a role holding exactly the verbs a test names, and a member whose only grants are
the ones a test gives — across the tenant or in one project — signed in by a bearer header."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from itertools import count

import sqlalchemy as sa
from sqlalchemy import insert as sa_insert

from tests.support.scaffolding import HubHarness, default_tenant, hub_scoped, seed_session, seed_user
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.store import schema
from winter_fleet.hub.tenancy import TenantId

_AT = datetime(2026, 7, 13, tzinfo=UTC)
_ROLES = count(1)


def seed_role(hub: HubHarness, verbs: Iterable[Permission], *, tenant: TenantId | None = None) -> str:
    """A defined role of ``tenant`` (the default one) holding exactly ``verbs``; its id."""
    tenant = tenant or default_tenant(hub.engine)
    role_id = f"rol_test{next(_ROLES):04d}"
    with hub.engine.begin() as conn:
        conn.execute(
            hub_scoped(
                sa_insert(schema.roles).values(
                    role_id=role_id, tenant_id=tenant, name=role_id, builtin=None, revision=1, created_at=_AT
                )
            )
        )
        for verb in set(verbs):
            conn.execute(
                hub_scoped(sa_insert(schema.role_verbs).values(role_id=role_id, verb=str(verb), tenant_id=tenant))
            )
    return role_id


def builtin_role(hub: HubHarness, role: Role, *, tenant: TenantId | None = None) -> str:
    """The id of ``tenant``'s built-in ``role``."""
    tenant = tenant or default_tenant(hub.engine)
    roles = schema.roles
    with hub.engine.connect() as conn:
        return conn.execute(
            hub_scoped(sa.select(roles.c.role_id).where(roles.c.tenant_id == tenant, roles.c.builtin == role.value))
        ).scalar_one()


def seed_member_with(
    hub: HubHarness, username: str, grants: Mapping[str | None, str], *, tenant: TenantId | None = None
) -> dict[str, str]:
    """A member of ``tenant`` (the default one) holding exactly ``grants`` — area (a project id, or ``None`` for the
    tenant) to role id — and no other; the bearer headers that sign them in."""
    tenant = tenant or default_tenant(hub.engine)
    user = seed_user(hub, username=username, role=Role.GUEST)
    with hub.engine.begin() as conn:
        rows = [(None, None), *grants.items()]
        for at, (project_id, role_id) in enumerate(rows, start=1):
            conn.execute(
                hub_scoped(
                    sa_insert(schema.grant_facts).values(
                        tenant_id=tenant,
                        holder_kind="user",
                        holder_id=user.user_id,
                        project_id=project_id,
                        role_id=role_id,
                        set_at=_AT.replace(second=at),
                        set_by="test",
                    )
                )
            )
    return {"Authorization": f"Bearer {seed_session(hub, user)}"}
