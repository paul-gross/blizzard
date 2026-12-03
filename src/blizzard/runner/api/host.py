"""The host's own reads — ``GET /api/host/registration`` and ``/environments``; ``/runners`` is
``src/blizzard/runner/api/host_runners.py``'s, ``/workspaces`` and ``/subscriptions``
``src/blizzard/runner/api/host_records.py``'s.

Each composes the served runners' own views, stamping each runner's id; none reads across runners
(``bzh:runner-scoped-store``). Read-only over their services (``bzh:controller-read-only``)."""

from __future__ import annotations

from collections.abc import Sequence

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from blizzard.foundation.instants import iso_utc
from blizzard.runner.api.app_roles import HostServedWorkspaces
from blizzard.runner.api.wiring import ServedRunners, ServedWorkspace, not_wired
from blizzard.runner.environments.repository import EnvBinding
from blizzard.runner.environments.workspaces import held_workspace_id
from blizzard.runner.hub.host_identity import ICurrentHostIdentity
from blizzard.runner.hub.host_registration import ICurrentHostRegistration
from blizzard.runner.store_label import RUNNER_STORE
from blizzard.runner.usage.repository import IReadHostLaneRepository
from blizzard.wire.runner_host import (
    HostEnvironmentListResponse,
    HostEnvironmentView,
    HostRegistrationView,
    HostWorkspaceEnvironmentsView,
)

router = APIRouter(prefix="/api/host", tags=["host"])


@router.get("/registration", response_model=HostRegistrationView)
@inject_sync
def host_registration(
    registration: FromDishka[ICurrentHostRegistration],
    host_identity: FromDishka[ICurrentHostIdentity],
    lane: FromDishka[IReadHostLaneRepository | None],
) -> HostRegistrationView:
    """Where the host stands with its hub: unregistered, or — holding a host token — what its latest report found,
    with the identity its first answered report recorded and the facts waiting on its own lane."""
    status = registration.current()
    identity = host_identity.current()
    return HostRegistrationView(
        state=status.state,
        host_id=identity.host_id if identity is not None else None,
        tenant_id=identity.tenant_id if identity is not None else None,
        host_name=status.host_name,
        answered_at=iso_utc(status.answered_at) if status.answered_at is not None else None,
        held_runner_ids=list(status.held_runner_ids),
        detail=status.detail,
        buffered_facts=lane.host_buffered_count() if lane is not None else 0,
    )


@router.get("/environments", response_model=HostEnvironmentListResponse)
@inject_sync
def list_environments(
    runners: FromDishka[ServedRunners], served_workspaces: FromDishka[HostServedWorkspaces]
) -> HostEnvironmentListResponse:
    """Every workspace's environments, held or free; a held one names its runner and its chunk's project."""
    workspaces = served_workspaces.current()
    declared = tuple(workspace.workspace_id for workspace in workspaces)
    held: list[tuple[str, str, EnvBinding]] = []
    for served, view in runners.views().served:
        if view.environments is None:
            raise not_wired(RUNNER_STORE)
        bound = view.config.bound_workspace_ids
        held.extend(
            (served.runner_id, held_workspace_id(binding.workspace_id, bound, declared), binding)
            for binding in view.environments.held_bindings()
        )
    return HostEnvironmentListResponse(
        workspaces=[
            HostWorkspaceEnvironmentsView(
                workspace_id=workspace.workspace_id,
                items=_workspace_environments(
                    workspace, [(rid, b) for rid, wid, b in held if wid == workspace.workspace_id]
                ),
            )
            for workspace in workspaces
        ]
    )


def _workspace_environments(
    workspace: ServedWorkspace, held: Sequence[tuple[str, EnvBinding]]
) -> list[HostEnvironmentView]:
    """The pool in order, each slot joined against the binding holding it; a binding off the pool, or a second one on
    a slot, gets its own row, so a held environment never vanishes."""
    by_env: dict[str, list[tuple[str, EnvBinding]]] = {}
    for holder in held:
        by_env.setdefault(holder[1].environment_id, []).append(holder)
    items: list[HostEnvironmentView] = []
    for env_id in workspace.env_pool:
        holders = by_env.pop(env_id, [])
        if not holders:
            items.append(HostEnvironmentView(environment_id=env_id))
        items.extend(_held_view(runner_id, binding) for runner_id, binding in holders)
    for holders in by_env.values():
        items.extend(_held_view(runner_id, binding) for runner_id, binding in holders)
    return items


def _held_view(runner_id: str, binding: EnvBinding) -> HostEnvironmentView:
    return HostEnvironmentView(
        environment_id=binding.environment_id,
        chunk_id=binding.chunk_id,
        held_since=iso_utc(binding.bound_at),
        held=True,
        runner_id=runner_id,
        project=binding.project_id,
    )
