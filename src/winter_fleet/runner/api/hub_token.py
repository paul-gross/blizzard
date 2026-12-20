"""``PUT /api/host/runners/{runner_id}/token`` — replace one of the host's runners' hub token, sealed in the host store.

Write-only: the value is never echoed, logged or recorded. The running runner takes the replaced token up at its next
identity check."""

from __future__ import annotations

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, SecretStr

from winter_fleet.foundation.secrets.value import SecretValueBlank
from winter_fleet.runner.api.federation import require_superuser
from winter_fleet.runner.api.host_runners import held_runner_ids
from winter_fleet.runner.api.problems import problem, reject_worker_credential
from winter_fleet.runner.api.wiring import ServedRunners, not_wired
from winter_fleet.runner.auth.session import RunnerSession
from winter_fleet.runner.hosting.ports import IReadHostedRunnerRepository
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.sealed_tokens import HubTokenRetired, HubTokens

router = APIRouter(prefix="/api/host", tags=["host"], dependencies=[Depends(reject_worker_credential)])


class HubTokenWrite(BaseModel):
    """The runner's new hub bearer token."""

    token: SecretStr


_HUB_TOKEN_PROBLEM = {"application/problem+json": {"schema": {"$ref": "#/components/schemas/RunnerProblem"}}}


@router.put(
    "/runners/{runner_id}/token",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
    responses={
        403: {"description": "Superuser required"},
        404: {"description": "No runner of this host has the id", "content": _HUB_TOKEN_PROBLEM},
        409: {"description": "The hub refused the runner's token as retired", "content": _HUB_TOKEN_PROBLEM},
        422: {"description": "A blank token", "content": _HUB_TOKEN_PROBLEM},
    },
)
@inject_sync
def set_runner_token(
    runner_id: str,
    body: HubTokenWrite,
    _session: Annotated[RunnerSession, Depends(require_superuser)],
    hosted: FromDishka[HostedRunnerService | None],
    runners: FromDishka[ServedRunners],
    stored: FromDishka[IReadHostedRunnerRepository],
    tokens: FromDishka[HubTokens | None],
) -> Response:
    """Seal ``token`` as the runner's hub token at its row's next revision. Any runner the host holds counts —
    served, halted, or hosted in its store and not started yet — so a halted runner's token can be set for its next
    start."""
    held = runners.views()
    view = next((view for served, view in held.served if served.runner_id == runner_id), None)
    if view is None and runner_id not in held_runner_ids(held, hosted, stored):
        return problem(404, "runner_unknown", f"this host holds no runner {runner_id}")
    if tokens is None:
        raise not_wired("sealed hub tokens")
    verdict = view.verdict if view is not None else None
    try:
        tokens.replace(runner_id, body.token.get_secret_value(), verdict=verdict)
    except SecretValueBlank as exc:
        return problem(422, "token_blank", str(exc))
    except HubTokenRetired as exc:
        return problem(409, "runner_retired", str(exc))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
