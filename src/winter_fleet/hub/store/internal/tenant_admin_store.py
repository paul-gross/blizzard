"""SQLAlchemy adapter for tenant administration (package-private).

``tenants`` and ``tenant_deletions`` are global, so the directory reads and renames through hub-level connections. A
creation runs in one identity unit of work, opened through ``src/winter_fleet/hub/store/scoped.py``'s
``ScopedConnections.founding``; the tenant's built-in roles, its first admin's membership and that membership's grant
are written on the unit, so they commit or roll back together."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select, update

from winter_fleet.auth_core import Role
from winter_fleet.foundation.tenants import TenantState
from winter_fleet.hub.auth.identity_transaction import IdentityWrites, IIdentityTransactions
from winter_fleet.hub.auth.memberships import MembershipFact, record_membership
from winter_fleet.hub.domain.graph.model import IWriteGraphRepository
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.locks import HubLock
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.projects.model import IWriteProjectRepository
from winter_fleet.hub.domain.tenancy.administration import (
    ITenantCreation,
    IWriteTenantDirectory,
    Tenant,
    TenantAdminUnknown,
)
from winter_fleet.hub.domain.urgency.ports import IWriteTenantSettings, IWriteUrgencyRepository
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections

# A declared exception of bzh:sibling-adapter-independence: tenant admin writes every tenant fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.graph_store import GraphStore

# A declared exception of bzh:sibling-adapter-independence: tenant admin writes every tenant fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.mark_icon_store import MarkIconStore

# A declared exception of bzh:sibling-adapter-independence: tenant admin writes every tenant fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.project_store import ProjectStore

# A declared exception of bzh:sibling-adapter-independence: tenant admin writes every tenant fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore

# A declared exception of bzh:sibling-adapter-independence: tenant admin writes every tenant fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.urgency_store import UrgencyStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for
from winter_fleet.hub.tenancy import StoreScope, TenantId

_t = s.tenants.c
#: Whether a deletion fact names the tenant a ``tenants`` row describes.
_DELETING = exists().where(s.tenant_deletions.c.tenant_id == _t.tenant_id)
#: When the tenant a ``tenants`` row describes closed — null while it is open.
_CLOSED_AT = (
    select(s.tenant_deletions.c.closed_at).where(s.tenant_deletions.c.tenant_id == _t.tenant_id).scalar_subquery()
)


def _tenant(row: Any) -> Tenant:
    return Tenant(
        tenant_id=TenantId(row.tenant_id),
        name=row.name,
        created_at=row.created_at,
        created_by=row.created_by,
        state=TenantState.OPEN if row.closed_at is None else TenantState.DELETING,
        closed_at=row.closed_at,
    )


class _TenantCreation:
    """One tenant's creation on its identity unit of work: the tenant's connections there, and the unit's own
    identity repositories."""

    def __init__(self, tenant: TenantId, connections: ScopedConnections, writes: IdentityWrites) -> None:
        self._tenant = tenant
        self._connections = connections
        self._writes = writes
        self._graphs = GraphStore(connections)
        self._mark_icons = MarkIconStore(connections)
        self._projects = ProjectStore(connections)
        self._urgencies = UrgencyStore(connections)
        self._tenant_settings = TenantSettingsStore(connections)

    @property
    def graphs(self) -> IWriteGraphRepository:
        return self._graphs

    @property
    def mark_icons(self) -> IWriteMarkIcons:
        return self._mark_icons

    @property
    def projects(self) -> IWriteProjectRepository:
        return self._projects

    @property
    def urgencies(self) -> IWriteUrgencyRepository:
        return self._urgencies

    @property
    def tenant_settings(self) -> IWriteTenantSettings:
        return self._tenant_settings

    def seed_hub_sequence(self) -> None:
        with self._connections.write("seed_hub_sequence") as conn:
            conn.execute(
                self._connections.insert(s.work_item_sequence).values(source=RESERVED_HUB_SOURCE_NAME, next_ref=1)
            )

    def grant_admin(self, user_id: str, *, by: str, at: datetime) -> None:
        if self._writes.users.get(user_id) is None:
            raise TenantAdminUnknown(user_id)
        record_membership(
            self._writes,
            MembershipFact(tenant_id=self._tenant, user_id=user_id, role=Role.ADMIN, set_at=at, set_by=by),
        )

    def seed_roles(self, *, at: datetime) -> None:
        self._writes.grants(self._tenant).seed_builtin_roles(at=at)


class TenantAdministrationStore:
    """Reads, renames and creates the hub's tenants."""

    def __init__(self, store: HubStoreConnections, identity: IIdentityTransactions) -> None:
        self._store = store
        self._identity = identity

    def list_tenants(self) -> list[Tenant]:
        """Every ``tenants`` row with its deletion's ``closed_at``, by id — a ``ten_`` id is a ULID, so that is
        creation order to the millisecond."""
        with self._store.read("list_tenants") as conn:
            rows = conn.execute(
                select(_t.tenant_id, _t.name, _t.created_at, _t.created_by, _CLOSED_AT.label("closed_at")).order_by(
                    _t.tenant_id
                )
            ).all()
        return [_tenant(row) for row in rows]

    def rename(self, transaction: Transaction, tenant: TenantId, name: str) -> Tenant:
        conn = connection_for(self._store.scoped(StoreScope(tenant)), transaction)
        row = conn.execute(
            update(s.tenants)
            .where(_t.tenant_id == tenant)
            .values(name=name)
            .returning(_t.tenant_id, _t.name, _t.created_at, _t.created_by)
        ).one()
        return Tenant(
            tenant_id=TenantId(row.tenant_id),
            name=row.name,
            created_at=row.created_at,
            created_by=row.created_by,
            state=TenantState.OPEN,
        )

    @contextmanager
    def create(self, tenant: TenantId, *, name: str, at: datetime, by: str) -> Generator[ITenantCreation, None, None]:
        with self._identity.begin(hub=[HubLock.TENANT_LIFECYCLE]) as writes:
            connections = writes.tenant_connections(StoreScope(tenant))
            with connections.founding("create_tenant", name=name, created_at=at, created_by=by):
                pass
            yield _TenantCreation(tenant, connections, writes)


_tenant_administration_store_conforms: type[IWriteTenantDirectory] = TenantAdministrationStore
