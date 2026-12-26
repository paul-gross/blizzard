"""Roles and grants, and every rule about who may grant, revoke, invite and remove. A grant is a fact
(``bzh:facts-not-status``): the newest per ``(holder, project)`` is in force, and one with no role revokes.

Each ``*_refusal`` answers why an actor may not act, or ``None``: nobody hands out, or takes from another, a verb they
do not hold in that area. They judge a :class:`TenantStanding` read inside the identity unit that writes the change.
The adapter is ``src/winter_fleet/hub/auth/internal/grant_repository.py`` (``bzh:dependency-inversion``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.permissions import ROLE_PERMISSIONS
from winter_fleet.hub.auth.reach import (
    TENANT,
    Area,
    AutomationIdentity,
    Grant,
    Principal,
    Project,
    Reach,
    Tenant,
    reach_of,
    tenant_grant,
)
from winter_fleet.hub.auth.reach import Role as TenantRole
from winter_fleet.hub.tenancy import TenantId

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


class BuiltinRoleMissing(LookupError):
    """Raised when the tenant holds no built-in role of the name asked for."""

    def __init__(self, role: Role) -> None:
        super().__init__(f"the tenant holds no built-in {role.value} role")
        self.role = role


class IReachListener(Protocol):
    """Told of every change to what a person reaches in a tenant, once it has committed."""

    def reach_changed(self, tenant: TenantId, user_id: str) -> None:
        """``user_id``'s grants in ``tenant`` changed."""
        ...


class IReadGrantRepository(Protocol):
    """One tenant's roles and grants, read."""

    def builtin_role_id(self, role: Role) -> str:
        """The id of the tenant's built-in ``role``; :class:`BuiltinRoleMissing` when it holds none."""
        ...

    def grants_of(self, holder_id: str) -> list[Grant]:
        """Every grant ``holder_id`` holds in force, each with its role, tenant-wide first and then by project."""
        ...

    def held(self) -> dict[str, list[Grant]]:
        """Every person's grants in force, by holder, each list ordered as :meth:`grants_of` orders one."""
        ...

    def builtin_roles(self) -> dict[Role, TenantRole]:
        """The tenant's built-in roles, each with the verbs it carries now."""
        ...


class IReadTenantGrants(Protocol):
    """Every tenant's grants, read outside any unit of work — how a request learns what its caller reaches."""

    def grants_of(self, tenant: TenantId, holder_id: str) -> list[Grant]:
        """Every grant ``holder_id`` holds in force in ``tenant``, as :meth:`IReadGrantRepository.grants_of`."""
        ...

    def held(self, tenant: TenantId) -> dict[str, list[Grant]]:
        """Every person's grants in force in ``tenant``, as :meth:`IReadGrantRepository.held`."""
        ...

    def builtin_roles(self, tenant: TenantId) -> dict[Role, TenantRole]:
        """``tenant``'s built-in roles, as :meth:`IReadGrantRepository.builtin_roles`."""
        ...


class IWriteGrantRepository(IReadGrantRepository, Protocol):
    """Adds seeding the built-in roles and recording grants."""

    def seed_builtin_roles(self, *, at: datetime) -> None:
        """Write the tenant's built-in roles of :data:`BUILTIN_ROLE_VERBS` and their verbs, created at ``at``."""
        ...

    def record(self, fact: GrantFact) -> None:
        """Append ``fact``; it is in force from now on for its ``(holder, project)``."""
        ...

    def revoke_all(self, holder_id: str, *, at: datetime, by: str) -> None:
        """Revoke every grant ``holder_id`` holds in force, whatever its area."""
        ...


# --- who a rule judges ------------------------------------------------------


@domain_model
@dataclass(frozen=True)
class Person:
    """A person whose grants a change would touch: what they hold in ``tenant`` while they are a member of it."""

    user_id: str
    tenant: TenantId
    member: bool
    grants: tuple[Grant, ...]
    #: Whether some other member holds ``admin`` across the tenant.
    another_admin: bool

    def reach(self) -> Reach:
        return reach_of(self.grants)

    def is_admin(self) -> bool:
        """Whether they hold ``admin`` across the tenant."""
        return _is_admin(self.grants)


#: Whoever a grant is held by.
type Holder = Person | AutomationIdentity


@domain_model
@dataclass(frozen=True)
class TenantStanding:
    """Who belongs to ``tenant``, what each holds there, and its built-in roles, as one read found them. A grant whose
    person holds no membership counts for nothing."""

    tenant: TenantId
    members: frozenset[str]
    held: Mapping[str, list[Grant]]
    roles: Mapping[Role, TenantRole]
    #: The members holding ``admin`` across the tenant.
    admins: frozenset[str]

    @classmethod
    def read(
        cls,
        tenant: TenantId,
        *,
        members: Iterable[str],
        held: Mapping[str, list[Grant]],
        roles: Mapping[Role, TenantRole],
    ) -> TenantStanding:
        belonging = frozenset(members)
        return cls(tenant, belonging, held, roles, frozenset(m for m in belonging if _is_admin(held.get(m, ()))))

    def person(self, user_id: str) -> Person:
        """``user_id`` as a rule judges them, member or not."""
        return Person(
            user_id=user_id,
            tenant=self.tenant,
            member=user_id in self.members,
            grants=self._grants(user_id),
            another_admin=bool(self.admins - {user_id}),
        )

    def acting(self, principal: Principal) -> Principal:
        """``principal`` reaching no more than their grants give in this read, so a grant lost since the request
        resolved them counts for nothing. A holder of ``membership:grant-any`` may be no member, and stands as is."""
        if _may_grant_anyone(principal):
            return principal
        now = reach_of(self._grants(principal.user_id))
        return replace(principal, reach=principal.reach.meet(now))

    def role(self, role: Role) -> TenantRole:
        """The tenant's built-in ``role``; :class:`BuiltinRoleMissing` when it holds none."""
        if role not in self.roles:
            raise BuiltinRoleMissing(role)
        return self.roles[role]

    def _grants(self, user_id: str) -> tuple[Grant, ...]:
        return tuple(self.held.get(user_id, ())) if user_id in self.members else ()


def _is_admin(grants: Iterable[Grant]) -> bool:
    held = tenant_grant(grants)
    return held is not None and held.role.builtin == Role.ADMIN.value


# --- the refusals -----------------------------------------------------------


class OwnGrant(Exception):
    """The actor would change their own grant."""

    def __init__(self) -> None:
        super().__init__("cannot change your own role")


class NotAMember(LookupError):
    """The person holds no membership in the tenant — answered exactly as a user id that does not exist, so a change
    never tells who else is on the hub."""

    def __init__(self, user_id: str) -> None:
        super().__init__("no such user")
        self.user_id = user_id


class LastAdmin(Exception):
    """The change would leave a tenant that has an ``admin`` member without one."""

    def __init__(self, user_id: str, tenant: TenantId) -> None:
        super().__init__(f"{user_id} is the last admin of {tenant}; make another member admin first")
        self.user_id = user_id
        self.tenant = tenant


class BuiltinAdmin(Exception):
    """The built-in ``admin`` role would be edited; it always carries every verb."""

    def __init__(self) -> None:
        super().__init__("the admin role cannot be changed")


class VerbLacked(Exception):
    """The actor lacks ``verb`` in ``area``, which the change asks of them: the first by name when it asks several."""

    def __init__(self, verbs: Iterable[Permission], area: Area) -> None:
        self.verb = min(verbs)
        self.area = area
        super().__init__(f"needs {self.verb}")


class VerbNeeded(VerbLacked):
    """The actor may not manage grants in the area at all."""

    def __init__(self, area: Area) -> None:
        super().__init__((Permission.USER_MANAGE,), area)


class OutranksActor(VerbLacked):
    """The holder holds a verb the actor lacks."""


class BeyondActor(VerbLacked):
    """The role carries a verb the actor lacks."""


type GrantRefusal = OwnGrant | VerbNeeded | NotAMember | OutranksActor | BeyondActor | LastAdmin | BuiltinAdmin


# --- the rules --------------------------------------------------------------


def grant_refusal(actor: Principal, subject: Holder, area: Area, to: TenantRole | None) -> GrantRefusal | None:
    """Why ``actor`` may not give ``subject`` the role ``to`` in ``area``, or take theirs away there (``None``).

    A holder of ``membership:grant-any`` changing a person's tenant-wide grant answers to :class:`OwnGrant` and
    :class:`LastAdmin` alone, and may name a person who is no member yet."""
    if _is_self(actor, subject):
        return OwnGrant()
    takes_admin = isinstance(area, Tenant) and (to is None or to.builtin != Role.ADMIN.value)
    if not (isinstance(subject, Person) and isinstance(area, Tenant) and _may_grant_anyone(actor)):
        if (refusal := _unmanaged(actor, subject, area)) is not None:
            return refusal
        reach = subject.reach() if isinstance(subject, Person) else reach_of((subject.grant,))
        if lacked := reach.verbs_in(area) - actor.reach.verbs_in(area):
            return OutranksActor(lacked, area)
        if to is not None and (beyond := _beyond(actor, to, area)) is not None:
            return beyond
    return _last_admin(subject) if takes_admin and isinstance(subject, Person) else None


def removal_refusal(actor: Principal, member: Person) -> GrantRefusal | None:
    """Why ``actor`` may not end ``member``'s membership, and with it every grant they hold: as :func:`grant_refusal`
    across the tenant, over the member's whole reach."""
    if _is_self(actor, member):
        return OwnGrant()
    if not _may_grant_anyone(actor):
        if (refusal := _unmanaged(actor, member, TENANT)) is not None:
            return refusal
        reach = member.reach()
        for area in (TENANT, *(Project(p) for p in sorted(reach.projects))):
            if lacked := reach.verbs_in(area) - actor.reach.verbs_in(area):
                return OutranksActor(lacked, area)
    return _last_admin(member)


def invitation_refusal(actor: Principal, role: TenantRole, area: Area) -> GrantRefusal | None:
    """Why ``actor`` may not issue, edit, or revoke an invitation to ``role`` in ``area``. A holder of
    ``membership:grant-any`` always may."""
    if _may_grant_anyone(actor):
        return None
    return _ungrantable(actor, role, area)


def role_edit_refusal(actor: Principal, role: TenantRole, verbs: frozenset[Permission]) -> GrantRefusal | None:
    """Why ``actor`` may not make ``verbs`` what ``role`` carries: every verb added or taken away is one they hold
    across the tenant."""
    if not actor.reach.allows(Permission.USER_MANAGE, TENANT):
        return VerbNeeded(TENANT)
    if role.builtin == Role.ADMIN.value:
        return BuiltinAdmin()
    if lacked := (role.verbs ^ verbs) - actor.reach.verbs_in(TENANT):
        return BeyondActor(lacked, TENANT)
    return None


def identity_refusal(
    actor: Principal, identity: AutomationIdentity | None, to: tuple[TenantRole, Area] | None
) -> GrantRefusal | None:
    """Why ``actor`` may not create an identity holding ``to`` (``identity`` ``None``), move ``identity`` to it, or
    remove ``identity`` (``to`` ``None``): they must manage grants, and hold the role's verbs, on both sides."""
    if identity is not None and _is_self(actor, identity):
        return OwnGrant()
    sides = [] if identity is None else [(identity.grant.role, identity.grant.area)]
    for role, area in sides if to is None else [*sides, to]:
        if (refusal := _ungrantable(actor, role, area)) is not None:
            return refusal
    return None


def may_act_as(actor: Principal, identity: AutomationIdentity) -> bool:
    """Whether ``actor`` may set something to act as ``identity``: they hold every verb of its grant, in its area."""
    return _beyond(actor, identity.grant.role, identity.grant.area) is None


def _may_grant_anyone(actor: Principal) -> bool:
    return Permission.MEMBERSHIP_GRANT_ANY in actor.hub_permissions


def _is_self(actor: Principal, subject: Holder) -> bool:
    if isinstance(subject, Person):
        return subject.user_id == actor.user_id
    return actor.identity is not None and subject.identity_id == actor.identity.identity_id


def _unmanaged(actor: Principal, subject: Holder, area: Area) -> VerbNeeded | NotAMember | None:
    if not actor.reach.allows(Permission.USER_MANAGE, area):
        return VerbNeeded(area)
    if isinstance(subject, Person) and not subject.member:
        return NotAMember(subject.user_id)
    return None


def _ungrantable(actor: Principal, role: TenantRole, area: Area) -> VerbNeeded | BeyondActor | None:
    if not actor.reach.allows(Permission.USER_MANAGE, area):
        return VerbNeeded(area)
    return _beyond(actor, role, area)


def _beyond(actor: Principal, role: TenantRole, area: Area) -> BeyondActor | None:
    counting = reach_of((Grant("", area, role),)).verbs_in(area)
    lacked = counting - actor.reach.verbs_in(area)
    return BeyondActor(lacked, area) if lacked else None


def _last_admin(person: Person) -> LastAdmin | None:
    return LastAdmin(person.user_id, person.tenant) if person.is_admin() and not person.another_admin else None


# --- what an actor may choose -----------------------------------------------


@domain_model
@dataclass(frozen=True)
class GrantChoices:
    """The changes the rules let ``actor`` make to each person of a tenant."""

    actor: Principal
    standing: TenantStanding

    def assignable(self, user_id: str) -> list[Role]:
        """Every built-in role ``actor`` may give ``user_id`` across the tenant — empty when the rules admit none."""
        person = self.standing.person(user_id)
        return [
            role
            for role in BUILTIN_ROLE_VERBS
            if role in self.standing.roles
            and grant_refusal(self.actor, person, TENANT, self.standing.roles[role]) is None
        ]

    def revocable(self, user_id: str) -> bool:
        """Whether ``actor`` may end ``user_id``'s membership."""
        return removal_refusal(self.actor, self.standing.person(user_id)) is None
