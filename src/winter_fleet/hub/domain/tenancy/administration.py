"""Tenant administration — a hub administrator creates, renames and lists the hub's tenants
(``blizzard-product:/plans/multi-tenancy/hub/spec/administration.md`` §Verbs, §Creating a tenant).

A tenant is created in one write transaction: its ``tenants`` row, the packaged graphs minted into it, its built-in
``hub`` work source's sequence, its ``default`` project (``blizzard-product:/plans/projects/hub/spec/model.md`` §Every
tenant starts with a project), its ``standard`` urgency and the settings naming it the default, and — when one is
named — its first admin's membership. Nothing of a tenant whose
creation failed survives, and a tenant is usable the moment its creation commits. A tenant's name is a label of 1 to 64
characters with no leading or trailing whitespace: it is never refused for being taken, and never stands in for the
tenant's id."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.tenants import TENANT_NAME_MAX_LENGTH, TenantState, is_tenant_name
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.graph.model import IWriteGraphRepository
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, Transaction
from winter_fleet.hub.domain.projects.color import ColorPick, least_used
from winter_fleet.hub.domain.projects.model import IWriteProjectRepository, Project
from winter_fleet.hub.domain.urgency.model import NO_MARK, Urgency
from winter_fleet.hub.domain.urgency.order import FIRST_POSITION
from winter_fleet.hub.domain.urgency.ports import IWriteTenantSettings, IWriteUrgencyRepository
from winter_fleet.hub.domain.urgency.settings import TenantSettings
from winter_fleet.hub.tenancy import TenantClosed, TenantId, UnknownTenant


@domain_model
@dataclass(frozen=True)
class Tenant:
    """One tenant as its administrators see it: its id, its name, when and by whom it was created, its state, and —
    while its deletion is underway — when it closed."""

    tenant_id: TenantId
    name: str
    created_at: datetime
    created_by: str
    state: TenantState
    closed_at: datetime | None = None


class TenantNameRefused(ValueError):
    """Raised when a tenant's name is not 1 to 64 characters with no leading or trailing whitespace; nothing is
    written."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"a tenant's name is 1 to {TENANT_NAME_MAX_LENGTH} characters with no leading or trailing whitespace"
        )
        self.name = name


def tenant_name(name: str) -> str:
    """``name``, when it has a tenant name's shape — 1 to 64 characters, no leading or trailing whitespace; else
    :class:`TenantNameRefused`. Inner whitespace is kept, and two tenants may share a name."""
    if not is_tenant_name(name):
        raise TenantNameRefused(name)
    return name


class TenantAdminUnknown(LookupError):
    """Raised when the user named as a new tenant's first admin does not exist; the tenant is not created."""

    def __init__(self, user_id: str) -> None:
        super().__init__(f"no user {user_id!r} to make the new tenant's admin")
        self.user_id = user_id


class IReadTenantDirectory(Protocol):
    """The hub's tenants, read hub-wide."""

    def list_tenants(self) -> list[Tenant]:
        """Every tenant the hub holds — open, or with its deletion underway and the time it closed — by id, which is
        creation order to the millisecond."""
        ...


class ITenantCreation(Protocol):
    """The writes one tenant's creation makes, each on the creation's one transaction."""

    @property
    def graphs(self) -> IWriteGraphRepository:
        """The new tenant's graphs, which the packaged graphs are minted into."""
        ...

    @property
    def mark_icons(self) -> IWriteMarkIcons:
        """The new tenant's mark icons, which its packaged graphs' icons are held in."""
        ...

    def seed_hub_sequence(self) -> None:
        """Seed the new tenant's built-in ``hub`` work source: its sequence row, numbering from 1."""
        ...

    @property
    def projects(self) -> IWriteProjectRepository:
        """The new tenant's projects, which its default project is written into."""
        ...

    @property
    def urgencies(self) -> IWriteUrgencyRepository:
        """The new tenant's urgencies, which its ``standard`` urgency is written into."""
        ...

    @property
    def tenant_settings(self) -> IWriteTenantSettings:
        """The new tenant's settings, seeded naming ``standard`` its default."""
        ...

    def grant_admin(self, user_id: str, *, by: str, at: datetime) -> None:
        """Make ``user_id`` an ``admin`` member of the new tenant; :class:`TenantAdminUnknown` when no such user
        exists."""
        ...


class IWriteTenantDirectory(IReadTenantDirectory, Protocol):
    """Adds the tenant writes."""

    def create(self, tenant: TenantId, *, name: str, at: datetime, by: str) -> AbstractContextManager[ITenantCreation]:
        """One transaction that takes the identity lock and then the tenant-lifecycle lock, inserts ``tenant``'s row
        and hands out the rest of its creation: committed when the block exits, rolled back — the row included — when
        it raises."""
        ...

    def rename(self, transaction: Transaction, tenant: TenantId, name: str) -> Tenant:
        """Rename ``tenant`` on its ordinary unit — which the unit's opener already confirmed open and locked — and
        answer it renamed, writing unconditionally."""
        ...


#: The key a tenant's ordinary unit of work is opened through: refuses a tenant that is closed or unknown.
TenantUnits = Callable[[TenantId], IHubTransactions]

#: The key the tenant-set-changed notice is taken under: told after every committed change to the tenant set or names.
TenantSetChanged = Callable[[], object]

#: The key the packaged-graph mint is taken under: reconciles the packaged graph set into the graphs and icons it is
#: handed.
PackagedGraphMint = Callable[[IWriteGraphRepository, IWriteMarkIcons], object]


#: The slug and display name of the project every tenant starts with. Nothing else sets it apart: it is renamed, and
#: its slug moved, like any other project.
DEFAULT_PROJECT_SLUG = "default"
DEFAULT_PROJECT_NAME = "Default"


class TenantAdministration:
    """Creates, renames and lists the hub's tenants.

    ``mint_packaged`` reconciles the packaged graph set into the graphs and icons it is handed. ``units`` opens a
    tenant's ordinary unit of work, which refuses a tenant that is closed or unknown. ``changed`` is told after every
    committed change to the tenant set or a tenant's name."""

    def __init__(
        self,
        *,
        tenants: IWriteTenantDirectory,
        units: Callable[[TenantId], IHubTransactions],
        mint_packaged: PackagedGraphMint,
        changed: Callable[[], object],
        pick: ColorPick,
        clock: IClock,
    ) -> None:
        self._pick = pick
        self._tenants = tenants
        self._units = units
        self._mint_packaged = mint_packaged
        self._changed = changed
        self._clock = clock

    def create(self, name: str, *, admin_user_id: str | None, by: str, door: Door = Door.API) -> Tenant:
        """Create a tenant named ``name`` in one transaction, holding its default project, its ``standard`` urgency and
        the settings naming it the default, and ``admin_user_id`` its first admin when named. The creator is granted
        nothing they did not name themselves for; each seeded record's ``create`` change names the creator and
        ``door``. :class:`TenantNameRefused` when ``name`` is not a tenant name's shape — nothing is created."""
        name = tenant_name(name)
        at = self._clock.now()
        tenant = TenantId(Id.mint(IdPrefix.TENANT, self._clock).value)
        with self._tenants.create(tenant, name=name, at=at, by=by) as creation:
            self._mint_packaged(creation.graphs, creation.mark_icons)
            creation.seed_hub_sequence()
            project, change = Project.new(
                DEFAULT_PROJECT_SLUG,
                DEFAULT_PROJECT_NAME,
                least_used((), self._pick),
                ChangeContext(actor=by, door=door),
                at=at,
            )
            creation.projects.create(project, change=change)
            ctx = ChangeContext(actor=by, door=door)
            standard, standard_change = Urgency.standard(ctx, at=at)
            creation.urgencies.create(standard, mark=NO_MARK, position=FIRST_POSITION, change=standard_change)
            settings, settings_change = TenantSettings.seed(tenant, standard, ctx, at=at)
            creation.tenant_settings.create(settings, change=settings_change)
            if admin_user_id is not None:
                creation.grant_admin(admin_user_id, by=by, at=at)
        self._changed()
        return Tenant(tenant_id=tenant, name=name, created_at=at, created_by=by, state=TenantState.OPEN)

    def rename(self, tenant: TenantId, name: str) -> Tenant:
        """Rename an open tenant; :class:`UnknownTenant` when no open tenant has the id, :class:`TenantNameRefused` when
        ``name`` is not a tenant name's shape — nothing is renamed."""
        name = tenant_name(name)
        try:
            with self._units(tenant).begin() as transaction:
                renamed = self._tenants.rename(transaction, tenant, name)
        except TenantClosed:
            raise UnknownTenant(tenant) from None
        self._changed()
        return renamed

    def list_tenants(self) -> list[Tenant]:
        return self._tenants.list_tenants()


__all__ = [
    "DEFAULT_PROJECT_NAME",
    "DEFAULT_PROJECT_SLUG",
    "IReadTenantDirectory",
    "ITenantCreation",
    "IWriteTenantDirectory",
    "Tenant",
    "TenantAdminUnknown",
    "TenantAdministration",
    "TenantNameRefused",
    "tenant_name",
]
