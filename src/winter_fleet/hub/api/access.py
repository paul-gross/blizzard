"""The one check of a verb against an area, and the gate every tenant route declares (``engineering:one-check``).

Every tenant route declares exactly one :func:`gate` or :func:`member`; a census test fails a route with none or two.
A gate judges in one order:

1. a verb the caller holds in no area answers ``403`` before anything is read — its area ``tenant`` for a gate at the
   tenant, ``project`` for any other, since no project is located yet;
2. the record, or the project, the gate is declared ``at`` is located — a missing one answers its ``404`` there, and
   one in a project the caller does not reach answers that very ``404``, so the two take one path before the route
   validates anything;
3. the verb is compared in that area — ``403 permission_required`` naming the verb and the area (``tenant`` or the
   project's slug).

A gate ``at`` a :class:`Locator` runs all three before the route. A gate at :data:`anywhere`, :data:`in_body`, or
:func:`each_of` runs the first alone: the route locates what its body or its listing names and asks
:meth:`Access.require` (or narrows to :meth:`Access.where`) itself. A second verb an act needs beside its gate is asked
for the same way. :class:`Access` is the only code that compares a verb with a reach, but for the rules of granting
(``src/winter_fleet/hub/auth/grants.py``), which weigh one reach against another.

Runner and host credentials never pass a gate: a machine credential answers ``403 machine_credential_forbidden``."""

# No postponed annotations here: FastAPI reads each gate's nested dependency annotations at runtime.
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, Final, Literal

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.platform_tracing.attributes import annotate_access, annotate_caller
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.auth_session import AdmittedTenant, caller_of, resolve_tenant
from winter_fleet.hub.api.problem_exceptions import ProblemFactory, ProblemHTTPException
from winter_fleet.hub.auth.grants import VerbLacked
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, TENANT_ONLY
from winter_fleet.hub.auth.reach import ALL_PROJECTS, TENANT, AllProjects, Area, Project, Tenant
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId

#: The area a refusal names before any project is located.
TENANT_AREA: Final = "tenant"
PROJECT_AREA: Final = "project"


@dto
@dataclass(frozen=True)
class Located:
    """The project a record lives in, and the ``404`` it answers when it is missing."""

    project_id: ProjectId
    not_found: ProblemFactory


@dto
@dataclass(frozen=True)
class Missing:
    """A record a gate's path names that does not exist, and the ``404`` it answers — the very answer a record hidden
    from the caller gives, so the two take one path, before the route validates anything."""

    not_found: ProblemFactory


class Access:
    """One request's caller and the one check of a verb against an area. Request-scoped: the gate and the route share
    one instance through :data:`RequestAccess`."""

    def __init__(self, identity: ResolvedIdentity, projects: IReadProjectRepository) -> None:
        self.identity = identity
        self._projects = projects

    @property
    def user_id(self) -> str:
        """The accountable person."""
        return self.identity.user_id

    def held_anywhere(self, verb: Permission) -> bool:
        """Whether ``verb`` counts in any area at all."""
        if verb in self.identity.permissions:
            return True
        if verb in TENANT_ONLY:
            return False
        return any(verb in verbs for verbs in self.identity.reach.projects.values())

    def allows(self, verb: Permission, area: Area) -> bool:
        """Whether ``verb`` counts in ``area``; a tenant-only verb counts at the tenant alone."""
        if isinstance(area, Tenant):
            return verb in self.identity.permissions
        if verb in TENANT_ONLY:
            return False
        return verb in self.identity.permissions or self.identity.reach.allows(verb, area)

    def sees(self, project_id: ProjectId) -> bool:
        """Whether the caller reaches ``project_id`` at all — any verb counts there."""
        return self.identity.reach.covers(project_id) or bool(self.identity.permissions - HUB_PERMISSIONS)

    def reached(self) -> list[ProjectId]:
        """The projects the caller's reach names, sorted."""
        return sorted(self.identity.reach.projects)

    def seen(self) -> AllProjects | frozenset[ProjectId]:
        """The projects :meth:`sees` answers for: every one when any verb is held across the tenant."""
        if self.identity.permissions - HUB_PERMISSIONS:
            return ALL_PROJECTS
        return frozenset(self.identity.reach.projects)

    def where(self, verb: Permission) -> AllProjects | frozenset[ProjectId]:
        """The projects ``verb`` counts in: every one when held across the tenant."""
        if verb in self.identity.permissions:
            return ALL_PROJECTS
        if verb in TENANT_ONLY:
            return frozenset()
        return self.identity.reach.where(verb)

    def project_limit(self, verb: Permission) -> frozenset[ProjectId] | None:
        """The project ids a domain operation may act on, or no limit for a tenant grant."""
        held = self.where(verb)
        return None if isinstance(held, AllProjects) else held

    def admitted(self, verb: Permission | None) -> None:
        """Record on the request's span that its gate allowed ``verb`` (``None`` for :func:`member`, which names
        none). A later refusal replaces it."""
        annotate_access(allowed=True, verb=verb)

    def refusing[Answer: Exception](self, answer: Answer, verb: Permission | None = None) -> Answer:
        """``answer``, to raise, recorded on the request's span as a refusal of ``verb`` — by default the gate's own.
        A route hiding a record, or refusing a verb, with an answer of its own raises it through here."""
        annotate_access(allowed=False, verb=verb)
        return answer

    def lacking(self, refusal: VerbLacked) -> ProblemHTTPException:
        """The ``403`` naming the verb and area a rule of granting refused the caller for. The gate's allowance on the
        request's span stands."""
        area = refusal.area
        return _refusal(refusal.verb, TENANT_AREA if isinstance(area, Tenant) else self._slug(area.project_id))

    def refuse_unheld(self, verb: Permission, *, at_tenant: bool) -> None:
        """``403`` before anything is read when ``verb`` counts nowhere."""
        if not self.held_anywhere(verb):
            raise self.refusing(_refusal(verb, TENANT_AREA if at_tenant else PROJECT_AREA), verb)

    def require(self, verb: Permission, area: Area, *, not_found: ProblemFactory | None = None) -> None:
        """Allow ``verb`` in ``area`` or refuse: ``403`` when it counts nowhere; the ``not_found`` answer — the
        project's own ``404`` by default — when ``area`` is a project the caller does not reach; else ``403`` naming
        the verb and the area."""
        self.refuse_unheld(verb, at_tenant=isinstance(area, Tenant))
        if self.allows(verb, area):
            return
        if isinstance(area, Project):
            if not self.sees(area.project_id):
                raise self.refusing(ProblemHTTPException(not_found or _project_not_found(area.project_id)), verb)
            raise self.refusing(_refusal(verb, self._slug(area.project_id)), verb)
        raise self.refusing(_refusal(verb, TENANT_AREA), verb)

    def require_seen(self, verb: Permission, project_id: ProjectId, not_found: ProblemFactory) -> None:
        """:meth:`require` in ``project_id`` for a record the caller named only indirectly — a dependency's
        prerequisite, a folded chunk's — where ``not_found`` is their answer: a project they do not reach answers it
        before any verb is weighed, and otherwise the verb is compared there."""
        if not self.sees(project_id):
            raise self.refusing(ProblemHTTPException(not_found), verb)
        self.require(verb, Project(project_id), not_found=not_found)

    def require_located(self, verb: Permission, located: Located | None) -> None:
        """:meth:`require` in the project of a record a locator found; nothing for one it found missing, which the
        route answers as its own ``404``."""
        if located is None:
            return
        self.require(verb, Project(located.project_id), not_found=located.not_found)

    def require_each(self, verb: Permission, located: list[Located | None]) -> None:
        """:meth:`require_located` for every record a body names, every hidden one answered as missing before any
        verb is compared — so a batch naming one record the caller cannot see changes none."""
        for one in located:
            if one is not None and not self.sees(one.project_id):
                raise self.refusing(ProblemHTTPException(one.not_found), verb)
        for one in located:
            self.require_located(verb, one)

    def _slug(self, project_id: ProjectId) -> str:
        project = self._projects.get(project_id)
        return project.slug if project is not None else PROJECT_AREA


def _refusal(verb: Permission, area: str) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems.permission_required_problem, verb, area))


def _project_not_found(project_id: ProjectId) -> ProblemFactory:
    return partial(problems_admin.project_not_found_problem, f"unknown project {project_id!r}")


@inject_sync
def request_access(
    request: Request,
    tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)],
    config: FromDishka[HubConfig],
    projects: FromDishka[IReadProjectRepository],
) -> Access:
    """The request's :class:`Access` — ``403`` for a machine credential, which no gate admits."""
    identity = tenant.identity
    if not isinstance(identity, ResolvedIdentity):
        raise ProblemHTTPException(problems.machine_credential_forbidden_problem)
    acting_as = identity.principal().identity
    annotate_caller(caller_of(request, config), automation_identity=None if acting_as is None else acting_as.name)
    return Access(identity, projects)


#: The request's :class:`Access`, shared by its gate and its route.
RequestAccess = Annotated[Access, Depends(request_access)]


#: A locator: a FastAPI dependency reading the record a route's path names — :class:`Missing` when it does not exist,
#: ``None`` when the route answers its absence itself.
type Locator = Callable[..., Located | Missing | None]


@dto
@dataclass(frozen=True)
class Deferred:
    """A gate whose area the route locates itself: a listing narrowed to :meth:`Access.where`, the project a body
    names, every record a body names, or a deprecated call's only project."""

    kind: Literal["anywhere", "in_body", "each_of", "the_calls_project"]
    of: Locator | None = None


#: Lists and streams: ``403`` only when held nowhere, then narrowed to :meth:`Access.where`.
anywhere: Final = Deferred("anywhere")
#: Ingest and creation: the project the body names, or its chunk's or its work items'.
in_body: Final = Deferred("in_body")
#: A deprecated route naming no project: the only one its caller sees.
the_calls_project: Final = Deferred("the_calls_project")


def each_of(locator: Locator) -> Deferred:
    """Every record of ``locator``'s kind a body names (:meth:`Access.require_each`)."""
    return Deferred("each_of", locator)


@inject_sync
def project_path(project: str, projects: FromDishka[IReadProjectRepository]) -> Located | Missing:
    """The ``{project}`` path segment's project, by id, slug or former slug."""
    not_found = partial(problems_admin.project_not_found_problem, f"unknown project {project!r}")
    found = projects.resolve(project)
    if found is None:
        return Missing(not_found)
    return Located(found.project_id, not_found)


@dto
@dataclass(frozen=True)
class GateSpec:
    """What a route's gate declares, for the census: its verb (``None`` for :func:`member`) and where it judges."""

    verb: Permission | None
    at: str
    or_hub: Permission | None = None


def _at_name(at: Tenant | Locator | Deferred) -> str:
    if isinstance(at, Tenant):
        return "tenant"
    if isinstance(at, Deferred):
        return at.kind
    return getattr(at, "__name__", repr(at))


def gate(
    verb: Permission, *, at: Tenant | Locator | Deferred = TENANT, or_hub: Permission | None = None
) -> Callable[..., ResolvedIdentity]:
    """The one gate of a tenant route: ``verb`` in the area ``at`` names. ``or_hub`` also admits any holder of that
    hub-level permission, member or not (on a :class:`~winter_fleet.hub.api.auth_session.TenantBoundAdmitting`
    router). The dependency answers the person acting."""
    spec = GateSpec(verb, _at_name(at), or_hub)

    if isinstance(at, Tenant):

        def _at_tenant(access: RequestAccess) -> ResolvedIdentity:
            if or_hub is None or or_hub not in access.identity.permissions:
                access.require(verb, TENANT)
            access.admitted(verb)
            return access.identity

        return _marked(_at_tenant, spec)

    if isinstance(at, Deferred):

        def _deferred(access: RequestAccess) -> ResolvedIdentity:
            access.refuse_unheld(verb, at_tenant=False)
            access.admitted(verb)
            return access.identity

        return _marked(_deferred, spec)

    def _held(access: RequestAccess) -> Access:
        access.refuse_unheld(verb, at_tenant=False)
        access.admitted(verb)
        return access

    def _at_record(
        access: Annotated[Access, Depends(_held)], located: Annotated[Located | Missing | None, Depends(at)]
    ) -> ResolvedIdentity:
        if isinstance(located, Missing):
            raise ProblemHTTPException(located.not_found)
        access.require_located(verb, located)
        return access.identity

    return _marked(_at_record, spec)


def member() -> Callable[..., ResolvedIdentity]:
    """The gate of a signed-in member's own things, whatever their role: any person acting in the tenant."""

    def _member(access: RequestAccess) -> ResolvedIdentity:
        access.admitted(None)
        return access.identity

    return _marked(_member, GateSpec(None, "member"))


def _marked(dependency: Callable[..., Any], spec: GateSpec) -> Callable[..., Any]:
    setattr(dependency, "__gate__", spec)  # noqa: B010 — a function carries no declared attribute to assign
    return dependency


def gate_of(dependency: object) -> GateSpec | None:
    """The gate ``dependency`` declares, or ``None`` when it is no gate."""
    spec = getattr(dependency, "__gate__", None)
    return spec if isinstance(spec, GateSpec) else None
