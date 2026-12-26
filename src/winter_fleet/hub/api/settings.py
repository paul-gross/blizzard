"""The tenant's settings routes — show and edit, keyed by nothing: the tenant the request resolved is the key.

An edit is a sparse merge with ``If-Match`` on the settings' ``revision``. Changing a default moves no chunk; it
decides only what is minted from then on."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.urgency.services import SettingsView as SettingsRead
from winter_fleet.hub.domain.urgency.services import TenantSettingsService, UrgencyReading
from winter_fleet.hub.domain.urgency.settings import DEFAULT_URGENCY_FIELD, TenantSettings, default_graph_name
from winter_fleet.wire.urgency import SettingsPatchRequest, SettingsView, UrgencyRef

Settings = FromDishka[TenantSettingsService]
Reading = FromDishka[UrgencyReading]

router = APIRouter(
    prefix="/api/settings",
    tags=["settings"],
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)


def _view(read: SettingsRead) -> SettingsView:
    return SettingsView(
        default_urgency=UrgencyRef(urgency_id=read.default.urgency_id, slug=read.default.slug),
        revision=read.settings.revision,
        updated_at=iso_utc(read.settings.updated_at),
        updated_by=read.settings.updated_by,
        default_graph=read.settings.default_graph,
    )


@router.get("", response_model=SettingsView, dependencies=[Depends(gate(Permission.FLEET_VIEW))])
@inject_sync
def get_settings(settings: Settings) -> SettingsView:
    """The tenant's settings."""
    return _view(settings.show())


@router.patch("", response_model=SettingsView)
@inject_sync
def patch_settings(
    request: SettingsPatchRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))],
    door: RequestDoor,
    settings: Settings,
    reading: Reading,
    if_match: Annotated[int | None, Header()] = None,
) -> SettingsView:
    """Edit the stated settings, keeping the revision on a no-op. 422 `urgency_unknown` for a `default_urgency`
    naming no urgency of the tenant, `urgency_retired` for a retired one, and 422 for `null`; 422 for a
    `default_graph` that is not a graph name, and `null` returns it to `default`; 409 on a stale `If-Match`."""
    sent = request.model_fields_set
    try:
        default = (
            reading.named(DEFAULT_URGENCY_FIELD, TenantSettings.named_default(request.default_urgency))
            if "default_urgency" in sent
            else UNSET
        )
        graph = default_graph_name(request.default_graph) if "default_graph" in sent else UNSET
        edited = settings.edit(
            change_context(identity, door), default_urgency=default, default_graph=graph, if_match=if_match
        )
    except ConfigFieldError as exc:
        raise ProblemHTTPException(
            partial(problems_admin.config_field_invalid_problem, "body", exc.field, exc.message, exc.code)
        ) from exc
    except ConfigRevisionConflict as exc:
        raise ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc))) from exc
    return _view(edited)
