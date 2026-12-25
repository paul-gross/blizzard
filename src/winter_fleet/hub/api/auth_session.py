"""Who a request speaks for and which tenant it acts in — the edge seam every route's gate
depends on.

A presented session is hashed and resolved via the **read** repository; the sliding-expiry
write is delegated to the domain (``bzh:controller-read-only``). ``auth.mode = "none"`` (the
default) short-circuits a person to the implicit operator identity.

:func:`resolve_tenant` is the one place a request's tenant is resolved, by the first rule that
applies: a machine credential (a runner or host bearer token) decides; else the
``X-Winter-Tenant`` header names it, checked against the caller's memberships; else the caller's
one membership settles it; else the request answers ``409 tenant_required``. Every people and fleet
router depends on it through :func:`tenant_bound`; :func:`require` checks a permission in the
resolved tenant and :func:`require_hub` one that is the hub's own.

A person names a tenant they hold no membership in and is answered ``404`` — except on a router
bound by :class:`TenantBoundAdmitting`, which admits a person holding its one hub-level permission
into any open tenant they name, acting there with that permission alone and no role."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Annotated

import structlog
from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.platform_tracing.attributes import Caller, annotate_caller, annotate_tenant
from winter_fleet.foundation.roles import collaborator, dto
from winter_fleet.foundation.tenants import DEPRECATED_TENANT_HEADER, TENANT_HEADER
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.auth import (
    UNRESOLVED_RUNNER_TOKEN,
    HostAuth,
    HostPrincipal,
    MachineCredentials,
    RunnerAuth,
    RunnerPrincipal,
    machine_credentials,
    resolved_runner,
)
from winter_fleet.hub.api.bearer import presented_bearer
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import declared_problem_response
from winter_fleet.hub.api.problems import (
    authentication_unresolved_problem,
    tenant_not_found_problem,
)
from winter_fleet.hub.api.resolution import admit_tenant_scope, present, request_scope
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.hashing import SessionId
from winter_fleet.hub.auth.memberships import IReadMembershipRepository
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, with_hub
from winter_fleet.hub.auth.reach import EMPTY_REACH, EVERY_VERB, Grant, reach_of, tenant_role
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.config import AUTH_MODE_NONE, HubConfig
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.tenancy import StoreScope, TenantClosed, TenantId, UnknownTenant
from winter_fleet.wire.tenant import NO_SUCH_TENANT

SESSION_COOKIE_NAME = "bz_session"

#: The header, documented once as an OpenAPI parameter component rather than on every operation, beside its
#: deprecated spelling.
TENANT_HEADER_COMPONENT = "TenantHeader"
DEPRECATED_TENANT_HEADER_COMPONENT = "DeprecatedTenantHeader"
TENANT_HEADER_PARAMETER: dict[str, object] = {
    "name": TENANT_HEADER,
    "in": "header",
    "required": False,
    "schema": {"type": "string"},
    "description": (
        "The id of the tenant the request acts in. A caller with one membership may omit it; a runner "
        "or host token acts in its own tenant, and a header naming another is refused 400."
    ),
}
DEPRECATED_TENANT_HEADER_PARAMETER: dict[str, object] = {
    "name": DEPRECATED_TENANT_HEADER,
    "in": "header",
    "required": False,
    "deprecated": True,
    "schema": {"type": "string"},
    "description": (
        f"The deprecated spelling of {TENANT_HEADER}, accepted until 0.9. Both naming different tenants is refused."
    ),
}

#: ASGI-scope key holding the identity the trace gate already resolved, so the route's own
#: dependency reuses it — one session lookup and one sliding-expiry touch per request.
_IDENTITY_SCOPE_KEY = "blizzard.resolved_identity"

#: The user id, username, and display name of the implicit operator.
OPERATOR = "operator"

#: One body for a tenant that does not exist and one the caller cannot enter, so the two are
#: indistinguishable.
_NO_SUCH_TENANT = NO_SUCH_TENANT

#: Whoever a request's tenant was resolved for: a person, a runner, or a runner host.
TenantCaller = ResolvedIdentity | RunnerPrincipal | HostPrincipal


def implicit_operator(tenant: TenantId | None) -> ResolvedIdentity:
    """The identity every request resolves to under ``auth.mode = "none"`` — the unauthenticated
    ``"operator"``: a hub administrator holding every verb across ``tenant``, shown as ``admin`` there, or with no
    tenant role at all on a hub-level route (``tenant`` ``None``). Nobody is a member."""
    role = None if tenant is None else Role.ADMIN
    reach = EMPTY_REACH if tenant is None else EVERY_VERB
    return ResolvedIdentity(
        user_id=OPERATOR,
        username=OPERATOR,
        display_name=OPERATOR,
        tenant=tenant,
        role=role,
        permissions=with_hub(reach.tenant, hub_admin=True),
        hub_admin=True,
        reach=reach,
    )


@dataclass(frozen=True)
class PresentedSession:
    """The session credential one request carries: the ``HttpOnly`` cookie or an
    ``Authorization: Bearer`` header (the CLI path, #96) — the cookie wins."""

    request: Request

    @property
    def id_hash(self) -> str | None:  # ast-grep-ignore: bzh:property-delegates
        """The digest to look the session up by, or ``None`` when none was presented."""
        session_id = self.request.cookies.get(SESSION_COOKIE_NAME) or presented_bearer(self.request)
        return None if session_id is None else SessionId(session_id).hash

    def caller(self) -> Caller:
        """Whom a resolved session speaks for: the board's cookie, else the operator's bearer."""
        return "board" if self.request.cookies.get(SESSION_COOKIE_NAME) else "operator"


def resolve_identity(
    request: Request, sessions: IReadSessionRepository | None, auth: AuthService | None, config: HubConfig
) -> ResolvedIdentity | None:
    """Resolve the presented session to the person it belongs to — hub-level, holding no tenant's
    role — or ``None`` when no session is presented, it does not resolve, or it has expired.

    Under ``auth.mode = "none"`` this never touches the container and always answers
    :func:`implicit_operator`."""
    mode = config.auth.mode
    if mode == AUTH_MODE_NONE:
        return implicit_operator(None)
    if _IDENTITY_SCOPE_KEY not in request.scope:
        request.scope[_IDENTITY_SCOPE_KEY] = _resolve_session(request, sessions, auth)
    return request.scope[_IDENTITY_SCOPE_KEY]


def _resolve_session(
    request: Request, sessions: IReadSessionRepository | None, auth: AuthService | None
) -> ResolvedIdentity | None:
    id_hash = PresentedSession(request).id_hash
    if id_hash is None:
        return None
    sessions = present(sessions, "session services")
    auth = present(auth, "session services")
    session = sessions.get_by_hash(id_hash)
    if session is None:
        return None
    return auth.touch_session(session, tenant=None)


def in_tenant(identity: ResolvedIdentity, tenant: TenantId, grants: Sequence[Grant]) -> ResolvedIdentity:
    """``identity``, a member of ``tenant``, acting there with what ``grants`` reach. Its role is the tenant-wide
    grant's — ``pending`` without one — and its permissions the reach's tenant-wide part, so every gate answers as it
    did when the membership's role decided."""
    reach = reach_of(grants)
    return ResolvedIdentity(
        user_id=identity.user_id,
        username=identity.username,
        display_name=identity.display_name,
        tenant=tenant,
        role=tenant_role(grants),
        permissions=with_hub(reach.tenant, hub_admin=identity.hub_admin),
        hub_admin=identity.hub_admin,
        reach=reach,
    )


@dto
@dataclass(frozen=True)
class AdmittedTenant:
    """One request's admitted tenant: whom it was resolved for (``identity``, whose tenant is
    ``scope.tenant``) and the tenant's name. Its services resolve through the request's scope."""

    identity: TenantCaller
    scope: StoreScope
    name: str


@inject_sync
def resolve_tenant(
    request: Request,
    open_tenants: FromDishka[OpenTenants],
    memberships: FromDishka[IReadMembershipRepository],
    grants: FromDishka[IReadTenantGrants],
    sessions: FromDishka[IReadSessionRepository | None],
    auth: FromDishka[AuthService | None],
    config: FromDishka[HubConfig],
    machine: Annotated[MachineCredentials, Depends(machine_credentials)],
) -> AdmittedTenant:
    """The tenant ``request`` acts in, by the first rule that applies — a machine credential, the
    ``X-Winter-Tenant`` header, the caller's one membership — else ``409 tenant_required``.

    A header disagreeing with a credential answers ``400``; a tenant that does not exist and one the
    caller cannot enter both answer the same ``404``; a person with no membership at all answers
    ``404``. Under oauth a request with neither a credential nor a session answers ``401``.

    Synchronous, so a first open of the tenant's scope, which reads the store, runs off the event loop."""
    return tenant_for_request(request, open_tenants, Members(memberships, grants), sessions, auth, machine, config)


class Members:
    """Who belongs to each tenant, and what their grants there reach. A grant counts only while its person holds a
    membership, so a non-member's grants are never read."""

    def __init__(self, memberships: IReadMembershipRepository, grants: IReadTenantGrants) -> None:
        self.memberships = memberships
        self.grants = grants

    def grants_of_member(self, tenant: TenantId, user_id: str) -> list[Grant] | None:
        """``user_id``'s grants in ``tenant`` while they are a member there, else ``None``."""
        if self.memberships.role_in(tenant, user_id) is None:
            return None
        return self.grants.grants_of(tenant, user_id)


def tenant_for_request(
    request: Request,
    open_tenants: OpenTenants,
    members: Members,
    sessions: IReadSessionRepository | None,
    auth: AuthService | None,
    machine: MachineCredentials,
    config: HubConfig,
) -> AdmittedTenant:
    """Resolve tenant admission with explicitly supplied process collaborators."""
    named = _named_tenant(request)
    credential = _machine_credential(request, machine)
    if credential is not None:
        if named is not None and named != credential.tenant_id:
            raise ProblemHTTPException(problems.tenant_credential_mismatch_problem)
        return _served(request, open_tenants, credential.tenant_id, credential)
    if config.auth.mode == AUTH_MODE_NONE:
        tenant = named if named is not None else open_tenants.only()
        if tenant is None:
            raise _tenant_required()
        return _served(request, open_tenants, tenant, implicit_operator(tenant))
    identity = resolve_identity(request, sessions, auth, config)
    if identity is None:
        raise ProblemHTTPException(partial(problems.authentication_required_problem, detail="authentication required"))
    if named is not None:
        grants = members.grants_of_member(named, identity.user_id)
        if grants is None:
            return _served(request, open_tenants, named, _admitted(request, identity, named))
        return _served(request, open_tenants, named, in_tenant(identity, named, grants))
    held = members.memberships.memberships_for(identity.user_id)
    if not held:
        raise _no_such_tenant()
    if len(held) > 1:
        raise _tenant_required()
    only = held[0].tenant_id
    return _served(
        request, open_tenants, only, in_tenant(identity, only, members.grants.grants_of(only, identity.user_id))
    )


def tenant_request(
    request: Request, tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)]
) -> Generator[AdmittedTenant]:
    """The admitted tenant, with the request resolving through a request scope beneath the tenant's scope until the
    request completes or is cancelled. Synchronous, so opening that scope runs off the event loop."""
    with request_scope(request, tenant.scope):
        yield tenant


#: The admitted tenant a dependency resolves its reads beneath — its request scope is open once this resolves.
RequestTenant = Annotated[AdmittedTenant, Depends(tenant_request)]


async def tenant_bound(request: Request, tenant: RequestTenant) -> None:
    """A router dependency: resolve the request's tenant, and record it on every log line and span
    the request produces, and on ``request.state.tenant_id`` for a handler that runs outside the
    request's log context. Async, so the log binding lands in the request's own context rather than
    a worker thread's copy of it."""
    request.state.tenant_id = tenant.scope.tenant
    structlog.contextvars.bind_contextvars(tenant_id=tenant.scope.tenant)
    annotate_tenant(tenant.scope.tenant, tenant.name)


@collaborator
@dataclass(frozen=True)
class TenantBoundAdmitting:
    """A router dependency standing where :func:`tenant_bound` would: the request's tenant resolves
    as :func:`resolve_tenant` resolves it, except that a person naming a tenant they hold no
    membership in is admitted when they hold the hub-level ``permission`` — acting there with that
    one permission and no role. A tenant that does not exist or is closed, a person without
    ``permission``, and every other caller answer exactly as on a plain tenant router.

    :func:`resolve_tenant` finds it among the matched route's dependencies, so it admits on exactly
    the routes of the router that lists it; a route there gates with :func:`require_either`, naming
    ``permission`` as the alternative to its tenant permission."""

    permission: Permission

    def __post_init__(self) -> None:
        if self.permission not in HUB_PERMISSIONS:
            raise ValueError(f"{self.permission!r} is no hub-level permission; only one of those admits a non-member")

    async def __call__(self, request: Request, tenant: RequestTenant) -> None:
        await tenant_bound(request, tenant)


def _route_admission(request: Request) -> Permission | None:
    """The hub-level permission the matched route's router admits a non-member under
    (:class:`TenantBoundAdmitting`), or ``None`` on a plain router."""
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return None
    for dependency in route.dependant.dependencies:
        if isinstance(dependency.call, TenantBoundAdmitting):
            return dependency.call.permission
    return None


def _admitted(request: Request, identity: ResolvedIdentity, tenant: TenantId) -> ResolvedIdentity:
    """``identity``, a person with no membership in ``tenant``, acting there under the hub-level
    permission the request's router admits — when they hold it; anyone else answers the ``404`` an
    unknown tenant does."""
    admitted = _route_admission(request)
    if admitted is None or admitted not in identity.permissions:
        raise _no_such_tenant()
    return ResolvedIdentity(
        user_id=identity.user_id,
        username=identity.username,
        display_name=identity.display_name,
        tenant=tenant,
        role=None,
        permissions=frozenset({admitted}),
        hub_admin=identity.hub_admin,
    )


def named_tenant_header(request: Request) -> str | None:
    """The tenant id ``request`` names under either header spelling; both naming different tenants answers
    ``409 tenant_required``."""
    current = request.headers.get(TENANT_HEADER)
    deprecated = request.headers.get(DEPRECATED_TENANT_HEADER)
    if current and deprecated and current != deprecated:
        raise _tenant_headers_disagree()
    return current or deprecated or None


def _named_tenant(request: Request) -> TenantId | None:
    named = named_tenant_header(request)
    return TenantId(named) if named else None


def _machine_credential(request: Request, machine: MachineCredentials) -> RunnerPrincipal | HostPrincipal | None:
    """The runner or host bearer token ``request`` carries, verified — in every auth mode."""
    runner = RunnerAuth.of(request, machine).principal
    if runner is not None:
        return runner
    return HostAuth.of(request, machine).principal


def _served(request: Request, open_tenants: OpenTenants, tenant: TenantId, identity: TenantCaller) -> AdmittedTenant:
    name = open_tenants.name(tenant)
    if name is None:
        raise _no_such_tenant()
    scope = StoreScope(tenant)
    try:
        admit_tenant_scope(request, scope)
    except (UnknownTenant, TenantClosed):
        raise _no_such_tenant() from None
    return AdmittedTenant(identity=identity, scope=scope, name=name)


def _no_such_tenant() -> HTTPException:
    return ProblemHTTPException(problems.tenant_not_found_problem)


def refuse_closed_tenant(request: Request, exc: Exception) -> JSONResponse:
    """Answer a request whose tenant closed, or was removed, after the request resolved it — its scoped
    write raised :class:`TenantClosed` or :class:`UnknownTenant` — as the tenant's next resolution would:
    ``401`` to the runner whose token resolved it, the ``404`` of a tenant that does not exist to anyone else."""
    assert isinstance(exc, TenantClosed | UnknownTenant)
    if resolved_runner(request) is not None:
        declared = declared_problem_response(
            request, authentication_unresolved_problem(instance=request.url.path, detail=UNRESOLVED_RUNNER_TOKEN)
        )
        return declared or JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": UNRESOLVED_RUNNER_TOKEN}
        )
    declared = declared_problem_response(request, tenant_not_found_problem(instance=request.url.path))
    return declared or JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": _NO_SUCH_TENANT})


def _tenant_required() -> HTTPException:
    return ProblemHTTPException(problems.tenant_required_problem)


def _tenant_headers_disagree() -> HTTPException:
    return ProblemHTTPException(problems.tenant_headers_disagree_problem)


def _caller_of(request: Request, config: HubConfig) -> Caller:
    if config.auth.mode == AUTH_MODE_NONE:
        return "operator"
    return PresentedSession(request).caller()


def granted(request: Request, tenant: AdmittedTenant, permission: Permission, config: HubConfig) -> ResolvedIdentity:
    """The person ``tenant`` was resolved for, holding ``permission`` there — else ``403``, for a
    person without it and for a machine credential, which no permission gate admits."""
    identity = tenant.identity
    if not isinstance(identity, ResolvedIdentity):
        raise ProblemHTTPException(problems.machine_credential_forbidden_problem)
    annotate_caller(_caller_of(request, config))
    if permission not in identity.permissions:
        raise ProblemHTTPException(partial(problems.permission_required_problem, permission))
    return identity


def require(permission: Permission) -> Callable[..., ResolvedIdentity]:
    """A dependency factory: the returned dependency resolves the request's tenant
    (:func:`resolve_tenant`) and the person acting in it, then raises ``403`` when that person's
    membership there lacks ``permission``."""

    @inject_sync
    def _dependency(
        request: Request, tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)], config: FromDishka[HubConfig]
    ) -> ResolvedIdentity:
        return granted(request, tenant, permission, config)

    return _dependency


def require_either(permission: Permission, alternative: Permission) -> Callable[..., ResolvedIdentity]:
    """:func:`require` admitting ``alternative`` in place of ``permission`` — the gate of a route on a
    :class:`TenantBoundAdmitting` router, whose admitted person holds the hub-level ``alternative``
    and no tenant permission."""

    @inject_sync
    def _dependency(
        request: Request, tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)], config: FromDishka[HubConfig]
    ) -> ResolvedIdentity:
        if isinstance(tenant.identity, ResolvedIdentity) and alternative in tenant.identity.permissions:
            return granted(request, tenant, alternative, config)
        return granted(request, tenant, permission, config)

    return _dependency


def require_hub(permission: Permission) -> Callable[..., ResolvedIdentity]:
    """A dependency factory for a hub-level route, which serves no tenant: the returned dependency
    resolves the person — ``401`` without a session under oauth — and raises ``403`` unless they
    hold the hub-level ``permission``."""

    @inject_sync
    def _hub_dependency(
        request: Request,
        sessions: FromDishka[IReadSessionRepository | None],
        auth: FromDishka[AuthService | None],
        config: FromDishka[HubConfig],
    ) -> ResolvedIdentity:
        if config.auth.mode == AUTH_MODE_NONE:
            annotate_caller("operator")
            return implicit_operator(None)
        identity = resolve_identity(request, sessions, auth, config)
        if identity is None:
            raise ProblemHTTPException(
                partial(problems.authentication_required_problem, detail="authentication required")
            )
        annotate_caller(PresentedSession(request).caller())
        if permission not in identity.permissions:
            raise ProblemHTTPException(partial(problems.permission_required_problem, permission))
        return identity

    return _hub_dependency
