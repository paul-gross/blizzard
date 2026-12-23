"""``GET /api/verbs`` — every tenant verb, what it allows, and where it can be held.

A read-only edge (``bzh:controller-read-only``) over the fixed vocabulary :mod:`winter_fleet.hub.auth.permissions`
declares; no hub-level permission is a tenant verb, so none is answered."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from winter_fleet.auth_core import Permission
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import require, tenant_bound
from winter_fleet.hub.auth.permissions import PROJECT_VERBS, VERB_HELP
from winter_fleet.wire.verbs import VerbView

router = APIRouter(
    prefix="/api", tags=["auth"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


@router.get("/verbs", response_model=list[VerbView], dependencies=[Depends(require(Permission.FLEET_VIEW))])
def verbs() -> list[VerbView]:
    """Each tenant verb with its help, ``held_in`` ``project`` when a project grant can carry it."""
    return [
        VerbView(verb=verb, help=help_, held_in="project" if verb in PROJECT_VERBS else "tenant")
        for verb, help_ in VERB_HELP.items()
    ]
