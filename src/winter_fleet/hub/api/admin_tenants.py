"""Tenant administration routes — hub-level, under ``TENANT_ADMIN``: create, list, rename and delete the hub's tenants,
and reconcile the packaged graphs into every open tenant. No route resolves a request tenant,
since each names the tenants it acts on itself."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Response, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.tenants import TenantDeletionState
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import require_hub
from winter_fleet.hub.api.door import RequestDoor
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.domain.tenancy.administration import (
    Tenant,
    TenantAdministration,
    TenantAdminUnknown,
    TenantNameRefused,
)
from winter_fleet.hub.domain.tenancy.teardown import LastTenant, TenantAlreadyDeleted, TenantTeardown
from winter_fleet.hub.graph_sync import GraphReconciliations, GraphSyncStatus, reconcile_open_tenants
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.tenancy import TenantId, UnknownTenant
from winter_fleet.wire.graph import GraphSyncEntry
from winter_fleet.wire.tenant import (
    AdminGraphSyncResponse,
    TenantCreateRequest,
    TenantDeletionResponse,
    TenantGraphSync,
    TenantRenameRequest,
    TenantView,
)

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(reject_runner_principal)])

TenantAdmin = Annotated[ResolvedIdentity, Depends(require_hub(Permission.TENANT_ADMIN))]


def _view(tenant: Tenant) -> TenantView:
    return TenantView(
        tenant_id=tenant.tenant_id,
        name=tenant.name,
        created_at=iso_utc(tenant.created_at),
        created_by=tenant.created_by,
        state=tenant.state,
        closed_at=iso_utc(tenant.closed_at) if tenant.closed_at is not None else None,
    )


@router.post("/tenants", response_model=TenantView, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_tenant(
    body: TenantCreateRequest, actor: TenantAdmin, door: RequestDoor, admin: FromDishka[TenantAdministration]
) -> TenantView:
    """Create a tenant in one transaction, its packaged graphs minted, its default project created through the
    request's door and, when named, its first admin granted; it is usable the moment this answers. ``404`` when
    ``admin_user_id`` names no user, ``422`` when the name is not a tenant name's shape — nothing is created."""
    try:
        tenant = admin.create(body.name, admin_user_id=body.admin_user_id, by=actor.user_id, door=door)
    except TenantNameRefused as exc:
        raise ProblemHTTPException(partial(problems_admin.tenant_name_refused_problem, str(exc))) from exc
    except TenantAdminUnknown as exc:
        raise ProblemHTTPException(partial(problems_admin.user_not_found_problem, "no such user")) from exc
    return _view(tenant)


@router.get("/tenants", response_model=list[TenantView], dependencies=[Depends(require_hub(Permission.TENANT_ADMIN))])
@inject_sync
def list_tenants(admin: FromDishka[TenantAdministration]) -> list[TenantView]:
    """Every tenant the hub holds, open or with its deletion underway, by id — creation order to the millisecond."""
    return [_view(tenant) for tenant in admin.list_tenants()]


@router.patch(
    "/tenants/{tenant_id}",
    response_model=TenantView,
    dependencies=[Depends(require_hub(Permission.TENANT_ADMIN))],
)
@inject_sync
def rename_tenant(tenant_id: str, body: TenantRenameRequest, admin: FromDishka[TenantAdministration]) -> TenantView:
    """Rename an open tenant; ``404`` when no open tenant has the id, ``422`` when the name is not a tenant name's
    shape."""
    try:
        return _view(admin.rename(TenantId(tenant_id), body.name))
    except TenantNameRefused as exc:
        raise ProblemHTTPException(partial(problems_admin.tenant_name_refused_problem, str(exc))) from exc
    except UnknownTenant as exc:
        raise ProblemHTTPException(problems.tenant_not_found_problem) from exc


@router.delete(
    "/tenants/{tenant_id}",
    response_model=TenantDeletionResponse,
    responses={
        status.HTTP_202_ACCEPTED: {"model": TenantDeletionResponse, "description": "The deletion is underway."},
        status.HTTP_404_NOT_FOUND: {"description": "No tenant has the id."},
        status.HTTP_409_CONFLICT: {"description": "The tenant is the hub's only open tenant."},
        status.HTTP_410_GONE: {"description": "The tenant was deleted."},
    },
)
@inject_sync
def delete_tenant(
    tenant_id: str, actor: TenantAdmin, teardown: FromDishka[TenantTeardown], response: Response
) -> TenantDeletionResponse:
    """Close a tenant and drain it inline under a row budget: ``200`` with the rows removed when the drain finishes
    inside it, else ``202`` while the ``tenant_teardown`` sweep carries on. A tenant whose deletion is underway answers
    ``202`` and is left as it is; one already deleted answers ``410``; the hub's only open tenant is refused ``409``."""
    tenant = TenantId(tenant_id)
    try:
        progress = teardown.delete(tenant, by=actor.user_id)
    except UnknownTenant as exc:
        raise ProblemHTTPException(problems.tenant_not_found_problem) from exc
    except LastTenant as exc:
        raise ProblemHTTPException(problems_admin.last_tenant_problem) from exc
    except TenantAlreadyDeleted as exc:
        raise ProblemHTTPException(partial(problems_admin.tenant_deleted_problem, "tenant deleted")) from exc
    if progress.state is TenantDeletionState.DELETING:
        response.status_code = status.HTTP_202_ACCEPTED
    return TenantDeletionResponse(tenant_id=tenant, state=progress.state, rows_removed=progress.rows_removed)


@router.post(
    "/graphs/sync",
    response_model=AdminGraphSyncResponse,
    dependencies=[Depends(require_hub(Permission.TENANT_ADMIN))],
)
@inject_sync
def sync_every_tenant(
    open_tenants: FromDishka[OpenTenants], reconciliations: FromDishka[GraphReconciliations]
) -> AdminGraphSyncResponse:
    """Reconcile the packaged graph set into every open tenant, each through its own stores, and answer per tenant.
    Always ``200``: a graph that fails is a ``failed`` row, and each ``ok`` carries its verdict."""
    reports = reconcile_open_tenants(open_tenants.refresh(), reconciliations)
    tenants = [
        TenantGraphSync(
            tenant_id=report.tenant,
            name=report.name,
            ok=all(o.status is not GraphSyncStatus.FAILED for o in report.outcomes),
            entries=[
                GraphSyncEntry(name=o.name, status=o.status.value, graph_id=o.graph_id, detail=o.detail)
                for o in report.outcomes
            ],
        )
        for report in reports
    ]
    return AdminGraphSyncResponse(ok=all(t.ok for t in tenants), tenants=tenants)
