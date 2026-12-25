"""The one check of a verb against an area, and the gate every tenant route declares (``engineering:one-check``).

Every tenant route declares exactly one :func:`gate` or :func:`member`; a census test fails a route with none or two.
A gate judges in one order:

1. a verb the caller holds in no area answers ``403`` before anything is read — its area ``tenant`` for a gate at the
   tenant, ``project`` for any other, since no project is located yet;
2. the record, or the project, the gate is declared ``at`` is located — a missing one is left to the route's own
   ``404``, and one in a project the caller does not reach answers exactly as that missing one would;
3. the verb is compared in that area — ``403 permission_required`` naming the verb and the area (``tenant`` or the
   project's slug).

A gate ``at`` a :class:`Locator` runs all three before the route. A gate at :data:`anywhere`, :data:`in_body`, or
:func:`each_of` runs the first alone: the route locates what its body or its listing names and asks
:meth:`Access.require` (or narrows to :meth:`Access.where`) itself. A second verb an act needs beside its gate is asked
for the same way. :class:`Access` is the only code that compares a verb with a reach.

Runner and host credentials never pass a gate: a machine credential answers ``403 machine_credential_forbidden``."""

# No postponed annotations here: FastAPI reads each gate's nested dependency annotations at runtime.
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, Final, Literal

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request
from fastapi.dependencies.utils import request_body_to_args, request_params_to_args
from fastapi.routing import APIRoute

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.platform_tracing.attributes import annotate, annotate_caller
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.auth_session import AdmittedTenant, caller_of, resolve_tenant
from winter_fleet.hub.api.problem_exceptions import ProblemFactory, ProblemHTTPException
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, TENANT_ONLY
from winter_fleet.hub.auth.reach import ALL_PROJECTS, TENANT, AllProjects, Area, Project, Tenant
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId

#: The span attributes a check that allowed records.
ACCESS_VERB: Final = "blizzard.access.verb"
ACCESS_AREA: Final = "blizzard.access.area"

#: The area a refusal names before any project is located.
TENANT_AREA: Final = "tenant"
PROJECT_AREA: Final = "project"


@dto
@dataclass(frozen=True)
class Located:
    """The project a record lives in, and the ``404`` it answers when it is missing."""

    project_id: ProjectId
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

    def where(self, verb: Permission) -> AllProjects | frozenset[ProjectId]:
        """The projects ``verb`` counts in: every one when held across the tenant."""
        if verb in self.identity.permissions:
            return ALL_PROJECTS
        if verb in TENANT_ONLY:
            return frozenset()
        return self.identity.reach.where(verb)

    def refuse_unheld(self, verb: Permission, *, at_tenant: bool) -> None:
        """``403`` before anything is read when ``verb`` counts nowhere."""
        if not self.held_anywhere(verb):
            raise _refusal(verb, TENANT_AREA if at_tenant else PROJECT_AREA)

    def require(self, verb: Permission, area: Area, *, not_found: ProblemFactory | None = None) -> None:
        """Allow ``verb`` in ``area`` or refuse: ``403`` when it counts nowhere; the ``not_found`` answer — the
        project's own ``404`` by default — when ``area`` is a project the caller does not reach; else ``403`` naming
        the verb and the area."""
        self.refuse_unheld(verb, at_tenant=isinstance(area, Tenant))
        if self.allows(verb, area):
            annotate({ACCESS_VERB: str(verb), ACCESS_AREA: _area_label(area)})
            return
        if isinstance(area, Project):
            if not self.sees(area.project_id):
                raise ProblemHTTPException(not_found or _project_not_found(area.project_id))
            raise _refusal(verb, self._slug(area.project_id))
        raise _refusal(verb, TENANT_AREA)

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
                raise ProblemHTTPException(one.not_found)
        for one in located:
            self.require_located(verb, one)

    def _slug(self, project_id: ProjectId) -> str:
        project = self._projects.get(project_id)
        return project.slug if project is not None else PROJECT_AREA


def _area_label(area: Area) -> str:
    return TENANT_AREA if isinstance(area, Tenant) else str(area.project_id)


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
    annotate_caller(caller_of(request, config))
    return Access(identity, projects)


#: The request's :class:`Access`, shared by its gate and its route.
RequestAccess = Annotated[Access, Depends(request_access)]


#: A locator: a FastAPI dependency reading the record a route's path names, ``None`` when it is missing.
type Locator = Callable[..., Located | None]


@dto
@dataclass(frozen=True)
class Deferred:
    """A gate whose area the route locates itself: a listing narrowed to :meth:`Access.where`, the project a body
    names, every record a body names, or a deprecated call's only project."""

    kind: Literal["anywhere", "in_body", "each_of", "the_calls_project", "of_flow"]
    of: Locator | None = None


#: Lists and streams: ``403`` only when held nowhere, then narrowed to :meth:`Access.where`.
anywhere: Final = Deferred("anywhere")
#: Ingest and creation: the project the body names, or its chunk's or its work items'.
in_body: Final = Deferred("in_body")
#: A deprecated route naming no project: the only one its caller sees.
the_calls_project: Final = Deferred("the_calls_project")
#: The projects that link a flow's repository.
of_flow: Final = Deferred("of_flow")


def each_of(locator: Locator) -> Deferred:
    """Every record of ``locator``'s kind a body names (:meth:`Access.require_each`)."""
    return Deferred("each_of", locator)


@inject_sync
def project_path(project: str, projects: FromDishka[IReadProjectRepository]) -> Located | None:
    """The ``{project}`` path segment's project, by id, slug or former slug; ``None`` when it names none."""
    found = projects.resolve(project)
    if found is None:
        return None
    return Located(found.project_id, partial(problems_admin.project_not_found_problem, f"unknown project {project!r}"))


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
            if or_hub is not None and or_hub in access.identity.permissions:
                annotate({ACCESS_VERB: str(or_hub), ACCESS_AREA: TENANT_AREA})
                return access.identity
            access.require(verb, TENANT)
            return access.identity

        return _marked(_at_tenant, spec)

    if isinstance(at, Deferred):

        def _deferred(access: RequestAccess) -> ResolvedIdentity:
            access.refuse_unheld(verb, at_tenant=False)
            return access.identity

        return _marked(_deferred, spec)

    def _held(access: RequestAccess) -> Access:
        access.refuse_unheld(verb, at_tenant=False)
        return access

    async def _at_record(
        request: Request, access: Annotated[Access, Depends(_held)], located: Annotated[Located | None, Depends(at)]
    ) -> ResolvedIdentity:
        if located is not None and not access.sees(located.project_id) and await _refused_as_invalid(request):
            # The route answers its validation 422 without running, as it does for a record that does not exist.
            return access.identity
        access.require_located(verb, located)
        return access.identity

    return _marked(_at_record, spec)


async def _refused_as_invalid(request: Request) -> bool:
    """Whether FastAPI refuses ``request`` with a validation ``422`` once its dependencies resolve: a parameter or a
    body the route declares does not validate. A gate leaves such a request to that ``422`` rather than answer a hidden
    record's ``404``, so a malformed request tells a hidden record from a missing one no more than a valid one does."""
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return False
    dependant = route.dependant
    errors: list[Any] = []
    pending = [dependant]
    while pending:
        current = pending.pop()
        for fields, received in (
            (current.query_params, request.query_params),
            (current.header_params, request.headers),
            (current.cookie_params, request.cookies),
        ):
            errors.extend(request_params_to_args(fields, received)[1])
        pending.extend(current.dependencies)
    if dependant.body_params:
        raw = await request.body()
        body: Any = None
        if raw:
            try:
                body = await request.json()
            except ValueError:
                return True
        embed = bool(getattr(route, "_embed_body_fields", False))
        errors.extend((await request_body_to_args(dependant.body_params, body, embed))[1])
    return bool(errors)


def member() -> Callable[..., ResolvedIdentity]:
    """The gate of a signed-in member's own things, whatever their role: any person acting in the tenant."""

    def _member(access: RequestAccess) -> ResolvedIdentity:
        return access.identity

    return _marked(_member, GateSpec(None, "member"))


def _marked(dependency: Callable[..., Any], spec: GateSpec) -> Callable[..., Any]:
    setattr(dependency, "__gate__", spec)  # noqa: B010 — a function carries no declared attribute to assign
    return dependency


def gate_of(dependency: object) -> GateSpec | None:
    """The gate ``dependency`` declares, or ``None`` when it is no gate."""
    spec = getattr(dependency, "__gate__", None)
    return spec if isinstance(spec, GateSpec) else None
