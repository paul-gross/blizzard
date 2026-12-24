"""The identity unit of work — the identity writes that must commit together, on one transaction.

Each identity repository alone commits every call on its own. A change that writes several of them must land whole or
not at all:
:meth:`IIdentityTransactions.begin` hands out the write repositories of every global identity table bound to one
transaction, committed when the block exits and rolled back when it raises. A tenant-owned write the same change makes
— the fact that an invitation was accepted, a new tenant's own rows — joins that transaction through
:attr:`IdentityWrites.tenant_connections`, and lands or rolls back with the identity writes. Units of work serialize:
each takes the ``IDENTITY`` lock before its first read, so a rule checked inside one — the last hub administrator, a
tenant's last admin — still holds when its writes commit. The concrete adapter lives at
``src/winter_fleet/hub/auth/internal/identity_transaction.py`` (``bzh:dependency-inversion``)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.hub.auth.facts import IWriteAuthFactsRepository
from winter_fleet.hub.auth.grants import IWriteGrantRepository
from winter_fleet.hub.auth.hub_admins import IWriteHubAdminRepository
from winter_fleet.hub.auth.identities import IWriteIdentityRepository
from winter_fleet.hub.auth.memberships import IWriteMembershipRepository
from winter_fleet.hub.auth.sessions import IWriteSessionRepository
from winter_fleet.hub.auth.superuser_bootstrap import IWriteSuperuserBootstrapRepository
from winter_fleet.hub.auth.users import IWriteUserRepository
from winter_fleet.hub.domain.kernel.locks import HubLock
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId


@dataclass(frozen=True)
class IdentityWrites:
    """The identity write repositories one unit of work holds; every read and write through them runs on its
    transaction and sees its earlier writes."""

    users: IWriteUserRepository
    identities: IWriteIdentityRepository
    sessions: IWriteSessionRepository
    memberships: IWriteMembershipRepository
    hub_admins: IWriteHubAdminRepository
    bootstrap: IWriteSuperuserBootstrapRepository
    auth_facts: IWriteAuthFactsRepository
    #: A tenant's connections on the unit's transaction, for the tenant-owned repositories a change builds over them:
    #: their first write takes the tenant's lock — refusing a tenant that does not exist or is closed, which rolls
    #: the whole unit back — and every write commits or rolls back with the identity writes. A unit that records a
    #: global row naming a tenant — a membership — opens a write here first, holding the tenant open until it commits.
    tenant_connections: Callable[[StoreScope], ScopedConnections]
    #: A tenant's roles and grants on the unit's transaction, over :attr:`tenant_connections`: the grant every
    #: membership fact is written beside commits or rolls back with it.
    grants: Callable[[TenantId], IWriteGrantRepository]


class IIdentityTransactions(Protocol):
    """Opens identity units of work."""

    def begin(self, *, hub: Sequence[HubLock] = ()) -> AbstractContextManager[IdentityWrites]:
        """One transaction over every identity write, holding the ``IDENTITY`` lock from its first statement and then
        each lock in ``hub`` (only ``TENANT_LIFECYCLE`` is admitted): committed when the block exits, rolled back when
        it raises."""
        ...
