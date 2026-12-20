"""The runner identity route — how a runner learns whom its bearer token names, or why the hub
refuses it.

The one ``/api/fleet`` path outside the fleet router's runner-principal gate: the gate refuses an
unresolved token before any handler runs, so a route behind it could never answer the refusal.
This route reads the token itself and answers every outcome, 200 or a typed 401."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from winter_fleet.foundation.flags import Flags
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.hub.api.auth import MachineCredentials, RunnerAuth, RunnerPrincipal, machine_credentials
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.hub.api.problems import runner_identity_problem
from winter_fleet.hub.domain.runners.registration import RunnerTokenRefused
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.wire.runner import RunnerIdentityView

router = APIRouter(prefix="/api/fleet", tags=["fleet"])


@router.get(
    "/identity",
    response_model=RunnerIdentityView,
)
@inject_sync
def get_runner_identity(
    request: Request,
    open_tenants: FromDishka[OpenTenants],
    flags: FromDishka[Flags],
    machine: Annotated[MachineCredentials, Depends(machine_credentials)],
) -> RunnerIdentityView | JSONResponse:
    """The id and name of the runner the presented bearer token names, and the tenant it was added
    in, or a 401 saying why the hub refuses it: ``missing``, ``unknown``, ``revoked`` or
    ``retired``, the last two naming the runner the token was issued to. Registers nothing and
    records no liveness."""
    try:
        identified = _identified(RunnerAuth.of(request, machine))
    except RunnerTokenRefused as exc:
        return problem_response(runner_identity_problem(exc, instance=request.url.path))
    return RunnerIdentityView(
        runner_id=identified.runner_id,
        runner_name=identified.runner_name,
        tenant_id=identified.tenant_id,
        tenant_name=open_tenants.name(identified.tenant_id),
        fleet_flags=flags.fleet_answer(),
    )


def _identified(auth: RunnerAuth) -> RunnerPrincipal:
    """The runner the token names, with the tenant it was added in, once :meth:`RunnerAuth.identify`
    admits the token; the principal is resolved from the same token. A token that stops resolving
    between the two reads is refused as ``unknown``."""
    auth.identify()
    principal = auth.principal
    if principal is None:
        raise RunnerTokenRefused(RunnerTokenRefusalReason.UNKNOWN)
    return principal
