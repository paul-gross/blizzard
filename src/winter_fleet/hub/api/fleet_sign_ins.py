"""``POST /api/fleet/sign-ins/confirm`` — a runner or host asks whether a person it signed in may still be signed in.

The one ``/api/fleet`` route either machine credential reaches: the credential's tenant decides, and a refused person
(``sign-in-ended``) is answered apart from a refused credential (401, or its retirement's 403)."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from winter_fleet.hub.api import problems
from winter_fleet.hub.api.auth import HostPrincipal, RunnerPrincipal, require_runner_or_host_principal
from winter_fleet.hub.api.auth_session import Members, tenant_bound
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.memberships import IReadMembershipRepository
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.runners.federation import SignInEnded, confirm_sign_in
from winter_fleet.wire.sign_in import SignInConfirmRequest, SignInConfirmResponse

router = APIRouter(
    prefix="/api/fleet/sign-ins",
    tags=["fleet"],
    dependencies=[Depends(require_runner_or_host_principal), Depends(tenant_bound)],
)


@router.post("/confirm", response_model=SignInConfirmResponse)
@inject_sync
def confirm(
    request: Request,
    body: SignInConfirmRequest,
    principal: Annotated[RunnerPrincipal | HostPrincipal, Depends(require_runner_or_host_principal)],
    users: FromDishka[IReadUserRepository | None],
    memberships: FromDishka[IReadMembershipRepository],
    grants: FromDishka[IReadTenantGrants],
) -> SignInConfirmResponse | JSONResponse:
    """The person's username, built-in role, and verbs across the credential's tenant while they hold ``fleet:view``
    there; ``sign-in-ended`` alike for a person who no longer does, one of another tenant, and an unknown id."""
    user = None if users is None else users.get(body.user_id)
    held = None if user is None else Members(memberships, grants).grants_of_member(principal.tenant_id, user.user_id)
    try:
        reach = confirm_sign_in(held)
    except SignInEnded as exc:
        return problem_response(problems.sign_in_ended_problem(exc, instance=request.url.path))
    assert user is not None  # a person with no user row holds no grants
    return SignInConfirmResponse(username=user.username, role=reach.role, verbs=list(reach.verbs))
