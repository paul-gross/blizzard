"""``GET /api/me`` — the resolved identity, every tenant it holds a membership in, and the
expanded permission set of the tenant the request resolves.

Public plane (no ``require(<permission>)``) and hub-level: a person with no membership must
reach this route to discover it, and a client reads it to choose a tenant before calling any
tenant route. It is the one route that distinguishes *anonymous* (no or expired session —
401) from *denied* (a resolved identity lacking a permission — 403), resolving the identity
directly."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from winter_fleet.auth_core import Role
from winter_fleet.foundation.tenants import DEPRECATED_TENANT_HEADER, TENANT_HEADER
from winter_fleet.hub.api.auth_session import implicit_operator, resolve_identity
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.hub.api.problems import authentication_required_problem
from winter_fleet.hub.api.resolution import present
from winter_fleet.hub.auth.memberships import IReadMembershipRepository, Membership
from winter_fleet.hub.auth.permissions import permissions_for
from winter_fleet.hub.auth.service import ASSIGNABLE_ROLES, AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.config import AUTH_MODE_NONE, HubConfig
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.tenancy import TenantId
from winter_fleet.wire.me import MeResponse, MeTenant

router = APIRouter(prefix="/api", tags=["auth"])


@router.get("/me", response_model=MeResponse)
@inject_sync
def me(
    request: Request,
    memberships_reader: FromDishka[IReadMembershipRepository | None],
    open_tenants: FromDishka[OpenTenants | None],
    sessions: FromDishka[IReadSessionRepository | None],
    auth: FromDishka[AuthService | None],
    config: FromDishka[HubConfig],
) -> MeResponse | JSONResponse:
    """Under ``auth.mode = "none"`` the implicit operator, a member of every open tenant; under
    ``oauth`` with a resolving session, the session's person; under ``oauth`` with none, 401.
    A header naming a tenant the caller cannot enter resolves no tenant — never a 404 here."""
    mode = config.auth.mode
    # An unwired store answers before anything is asked of the caller's session.
    if mode != AUTH_MODE_NONE:
        present(memberships_reader, "membership repository")
    identity = resolve_identity(request, sessions, auth, config)
    if identity is None:
        return problem_response(
            authentication_required_problem(instance=request.url.path, detail="not authenticated"),
        )
    if mode == AUTH_MODE_NONE:
        tenants = _operator_tenants(open_tenants)
        only = tenants[0] if len(tenants) == 1 else None
    else:
        assert memberships_reader is not None  # oauth resolved the reader above
        memberships = memberships_reader.memberships_for(identity.user_id)
        tenants = _open(present(open_tenants, "open tenants"), memberships, hub_admin=identity.hub_admin)
        # A headerless tenant route settles on the one membership in force, a closed tenant's counted.
        only = tenants[0] if len(memberships) == 1 and len(tenants) == 1 else None
    current, deprecated = request.headers.get(TENANT_HEADER), request.headers.get(DEPRECATED_TENANT_HEADER)
    named = current or deprecated
    resolved = next((t for t in tenants if t.tenant_id == named), None) if named else only
    if current and deprecated and current != deprecated:
        resolved = None  # two header spellings naming different tenants resolve none

    role = None if resolved is None else Role(resolved.role)
    return MeResponse(
        user_id=identity.user_id,
        username=identity.username,
        display_name=identity.display_name,
        role=role,
        permissions=[*sorted(permissions_for(role, identity.hub_admin))],
        assignable_roles=[*ASSIGNABLE_ROLES],
        tenants=tenants,
        hub_admin=identity.hub_admin,
        public_url=config.public_address,
    )


def _tenant(tenant: TenantId, name: str, role: Role, *, hub_admin: bool) -> MeTenant:
    return MeTenant(tenant_id=tenant, name=name, role=role, permissions=[*sorted(permissions_for(role, hub_admin))])


def _operator_tenants(open_tenants: OpenTenants | None) -> list[MeTenant]:
    """The implicit operator's: an ``admin`` membership in every open tenant."""
    if open_tenants is None:
        return []
    operator = implicit_operator(None)
    every = open_tenants.every()
    return [_tenant(t, every[t], Role.ADMIN, hub_admin=operator.hub_admin) for t in sorted(every)]


def _open(open_tenants: OpenTenants, memberships: list[Membership], *, hub_admin: bool) -> list[MeTenant]:
    """``memberships``, each in a tenant that is still open."""
    return [
        _tenant(m.tenant_id, name, m.role, hub_admin=hub_admin)
        for m in memberships
        if (name := open_tenants.name(m.tenant_id)) is not None
    ]
