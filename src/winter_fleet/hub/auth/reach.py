"""What a caller reaches: the areas a grant can name, the roles and grants a tenant holds, the verbs those grants add up
to in each area, and the principal a signed-in request resolves to.

A :class:`Reach` holds the verbs held across the tenant and those each project adds. A tenant-only verb counts at the
tenant alone, so one in a project grant counts nowhere. :meth:`Reach.meet` is the overlap of two reaches
(``engineering:reach-is-the-overlap``): a verb is allowed in an area only where both sides allow it there."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, final

from winter_fleet.auth_core import Permission
from winter_fleet.auth_core import Role as BuiltinRole
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.permissions import PROJECT_VERBS, TENANT_ONLY

if TYPE_CHECKING:  # a client verb loads this module; the projects domain stays out of it
    from winter_fleet.hub.domain.projects.model import ProjectId

#: Every verb a tenant role can carry — what ``admin`` holds, computed rather than stored.
TENANT_VERBS: frozenset[Permission] = TENANT_ONLY | PROJECT_VERBS

#: How a built-in role was seeded; survives a rename.
type Builtin = Literal["guest", "contributor", "admin"]


@final
@domain_model
@dataclass(frozen=True)
class Tenant:
    """The whole of the request's tenant, as the area a grant names."""


#: The one tenant area.
TENANT = Tenant()


@domain_model
@dataclass(frozen=True)
class Project:
    """One project of the request's tenant, as the area a grant names."""

    project_id: ProjectId


type Area = Tenant | Project


@final
@domain_model
@dataclass(frozen=True)
class AllProjects:
    """Every project: what :meth:`Reach.where` answers for a verb held across the tenant."""


ALL_PROJECTS = AllProjects()


@domain_model
@dataclass(frozen=True)
class Role:
    """A tenant's role: its name, how it was seeded when it is one of the built-in three, and the verbs it carries."""

    role_id: str
    name: str
    builtin: Builtin | None
    verbs: frozenset[Permission]
    revision: int


@domain_model
@dataclass(frozen=True)
class Grant:
    """``holder`` — a person's user id or an automation identity's — holds ``role`` in ``area``. At most one per
    ``(holder, area)``."""

    holder: str
    area: Tenant | Project
    role: Role


@domain_model
@dataclass(frozen=True)
class Reach:
    """The verbs held across the tenant, and those each project adds. A tenant-only verb is never kept for a project."""

    tenant: frozenset[Permission] = frozenset()
    projects: Mapping[ProjectId, frozenset[Permission]] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        kept = {p: verbs - TENANT_ONLY for p, verbs in self.projects.items()}
        object.__setattr__(self, "projects", MappingProxyType({p: v for p, v in kept.items() if v}))

    def __hash__(self) -> int:
        return hash((self.tenant, frozenset(self.projects.items())))

    def verbs_in(self, area: Area) -> frozenset[Permission]:
        """The verbs that count in ``area``: the tenant's, and in a project those its grant adds."""
        if isinstance(area, Tenant):
            return self.tenant
        return self.tenant | self.projects.get(area.project_id, frozenset())

    def allows(self, verb: Permission, area: Area) -> bool:
        """Whether ``verb`` counts in ``area``; a tenant-only verb counts at the tenant alone."""
        if verb in TENANT_ONLY and not isinstance(area, Tenant):
            return False
        return verb in self.verbs_in(area)

    def covers(self, project: ProjectId) -> bool:
        """Whether any verb counts in ``project``."""
        return bool(self.verbs_in(Project(project)))

    def where(self, verb: Permission) -> AllProjects | frozenset[ProjectId]:
        """Where ``verb`` is held: every project when held across the tenant, else the projects that grant it."""
        if verb in self.tenant:
            return ALL_PROJECTS
        return frozenset(p for p, verbs in self.projects.items() if verb in verbs)

    def includes(self, other: Reach) -> bool:
        """Whether every verb ``other`` holds in any area is held here in that area too."""
        if not other.tenant <= self.tenant:
            return False
        return all(other.verbs_in(Project(p)) <= self.verbs_in(Project(p)) for p in other.projects)

    def meet(self, other: Reach) -> Reach:
        """The overlap: each verb in each area that both sides allow there."""
        named = set(self.projects) | set(other.projects)
        return Reach(
            tenant=self.tenant & other.tenant,
            projects={p: self.verbs_in(Project(p)) & other.verbs_in(Project(p)) for p in named},
        )


@domain_model
@dataclass(frozen=True)
class AutomationIdentity:
    """A named holder of exactly one role in one area, that something other than a person acts as."""

    identity_id: str
    name: str
    grant: Grant


def reach_of(grants: Iterable[Grant]) -> Reach:
    """What ``grants`` — one person's in one tenant — add up to. Only a member's grants count: a person with no
    membership is given no grants to read."""
    tenant: frozenset[Permission] = frozenset()
    projects: dict[ProjectId, frozenset[Permission]] = {}
    for grant in grants:
        if isinstance(grant.area, Tenant):
            tenant |= grant.role.verbs
        else:
            projects[grant.area.project_id] = projects.get(grant.area.project_id, frozenset()) | grant.role.verbs
    return Reach(tenant=tenant, projects=projects)


#: The reach of a caller holding no verb anywhere.
EMPTY_REACH = Reach()

#: The reach of a caller holding every verb across the tenant.
EVERY_VERB = Reach(tenant=TENANT_VERBS)


def tenant_grant(grants: Iterable[Grant]) -> Grant | None:
    """The tenant-wide grant among ``grants``, if any."""
    return next((g for g in grants if isinstance(g.area, Tenant)), None)


def tenant_role(grants: Iterable[Grant]) -> BuiltinRole:
    """The role a client is shown for a member holding ``grants``: the tenant-wide grant's built-in role, else
    ``pending`` — the word for a role that allows nothing across the tenant. Never ``None`` for a member."""
    held = tenant_grant(grants)
    if held is None or held.role.builtin is None:
        return BuiltinRole.PENDING
    return BuiltinRole(held.role.builtin)


@final
@domain_model
@dataclass(frozen=True)
class Session:
    """A person signed in with a session — the board's cookie or the CLI's bearer."""


#: How a caller came. ``Session`` is its only kind so far.
type Via = Session


@domain_model
@dataclass(frozen=True)
class Principal:
    """Whoever is calling, in one tenant: the accountable person, how they came, the automation identity they act as,
    the reach they hold there, and the hub-level permissions of a hub administrator."""

    user_id: str
    via: Via
    identity: AutomationIdentity | None
    reach: Reach
    hub_permissions: frozenset[Permission]
