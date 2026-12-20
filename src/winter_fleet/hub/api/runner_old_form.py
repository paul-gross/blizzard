"""The one place the hub still serves the 0.5 runner's form of a runner's binding and declining reasons.

The published ``RunnerBindingView`` and ``RunnerDecliningView`` declare no ``agents`` and no ``lever``. A runner
on a line below 0.6 requires both when it parses the registration response and its own ``GET
/api/fleet/runners/{runner_id}`` read, so those two runner-reached routes answer it through this module: the
published body, plus each binding's ``agents`` (the runner's shared count, ``0`` where it sent none) and each
declining reason's ``lever`` (the stored lever, raw). Nothing else serves either field, and the old-form shapes
live nowhere but here, so they never reach the OpenAPI document.

This module is deleted in the change that raises the version window's floor to 0.6."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import status
from fastapi.responses import JSONResponse
from packaging.version import InvalidVersion, Version

from winter_fleet.hub.domain.runners.registration import RunnerRegistration
from winter_fleet.wire.runner import RunnerRegistrationResponse, RunnerView

#: The first line whose runners read neither field.
_FIRST_PUBLISHED_LINE = (0, 6)


def serves_old_form(reported_version: str | None) -> bool:
    """Whether a runner reporting ``reported_version`` is below 0.6; no version, or one that does not parse, is not."""
    if reported_version is None:
        return False
    try:
        release = (*Version(reported_version).release, 0)
    except InvalidVersion:
        return False
    return (release[0], release[1]) < _FIRST_PUBLISHED_LINE


def registration_response(
    response: RunnerRegistrationResponse, *, reported_version: str | None, agents: int | None
) -> RunnerRegistrationResponse | JSONResponse:
    """``response`` as published, or its body with each binding's ``agents`` for a runner below 0.6."""
    if not serves_old_form(reported_version):
        return response
    body = response.model_dump(mode="json")
    _add_agents(body["bindings"], agents)
    return JSONResponse(content=body, status_code=status.HTTP_201_CREATED)


def runner_view_response(view: RunnerView, registration: RunnerRegistration) -> RunnerView | JSONResponse:
    """``view`` as published, or its body with each binding's ``agents`` and each declining reason's ``lever`` for
    a runner below 0.6."""
    if not serves_old_form(registration.reported_version):
        return view
    body = view.model_dump(mode="json")
    _add_agents(body["bindings"], registration.agents)
    for reason, stored in zip(body["declining"], registration.declining, strict=True):
        reason["lever"] = stored.lever
    return JSONResponse(content=body)


def _add_agents(bindings: Sequence[dict[str, Any]] | None, agents: int | None) -> None:
    for binding in bindings or ():
        binding["agents"] = agents or 0
