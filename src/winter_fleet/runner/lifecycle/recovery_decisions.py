"""Pure decisions for reconciling local bindings with hub routes."""

from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.runner.environments.recovery import BindingRecovery, BindingRelease
from winter_fleet.runner.environments.repository import EnvBinding, IdentifiedBinding
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.route_binding import holds_route, route_is_disjoint
from winter_fleet.runner.node_steps.chunk_state import ChunkState


def replacement_handoff(
    view: ChunkState, item: BindingRecovery | BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    return (
        view.status == ChunkStatus.RUNNING
        and view.route_runner_id == runner_id
        and view.route_id is not None
        and view.route_id != item.route_id
        and view.pause is None
        and view.decision is None
        and holds_route(view, bindings)
    )


def replacement_mismatch_handoff(
    view: ChunkState, item: BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    if (
        view.status != ChunkStatus.RUNNING
        or view.route_runner_id != runner_id
        or view.route_id is None
        or view.route_id == item.route_id
        or view.pause is not None
        or view.decision is not None
        or view.route_workspace_id is None
        or view.route_environment_ids is None
        or not bindings
        or any(binding.workspace_id != view.route_workspace_id for binding in bindings)
    ):
        return False
    local = {binding.environment_id for binding in bindings}
    route = set(view.route_environment_ids)
    return (
        len(local) == len(bindings)
        and len(route) == len(view.route_environment_ids)
        and bool(local & route)
        and local != route
    )


def old_tenure_ended(
    view: ChunkState, item: BindingRecovery | BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    if view.status in TERMINAL_STATUSES:
        return view.route_id in (None, item.route_id) and view.route_runner_id in (None, runner_id)
    if view.route_id is None and view.route_runner_id is None:
        return view.status == ChunkStatus.READY or (
            isinstance(item, BindingRelease)
            and item.kind == "incomplete-binding"
            and view.status == ChunkStatus.NEEDS_HUMAN
            and view.decision is None
            and view.pause is None
        )
    if view.route_id is None or view.route_id == item.route_id or view.route_runner_id is None:
        return False
    if view.route_runner_id == runner_id and replacement_handoff(view, item, runner_id, bindings):
        return True
    return route_is_disjoint(view, bindings)


def mismatch_held(
    lease: Lease, runner_id: str, bindings: list[EnvBinding], view: ChunkState | None, *, confirmed_missing: bool
) -> bool:
    if view is None:
        return lease.pid is None and not confirmed_missing
    if (
        view.route_id is None
        and view.route_runner_id is None
        and (view.status == ChunkStatus.READY or view.status in TERMINAL_STATUSES)
    ):
        return False
    # Ownership reconciliation may abandon the old lease only when no held
    # local environment can belong to the replacement route.
    if (
        view.route_runner_id is not None
        and view.route_runner_id != runner_id
        and view.route_id is not None
        and bool(view.route_environment_ids)
        and route_is_disjoint(view, bindings)
    ):
        return False
    if (
        view.status != ChunkStatus.RUNNING
        or view.route_runner_id != runner_id
        or (lease.pid is None and view.route_id is None)
        or view.route_workspace_id is None
        or view.route_environment_ids is None
        or (lease.pid is None and (view.pause is not None or view.decision is not None))
    ):
        return lease.pid is None
    return not holds_route(view, bindings)


def recovery_candidate(
    lease: Lease, runner_id: str, identified: tuple[IdentifiedBinding, ...], view: ChunkState | None
) -> BindingRecovery | None:
    bindings = [row.binding for row in identified]
    if any(b.workspace_id is None for b in bindings):
        return None
    if (
        view is None
        or view.status != ChunkStatus.RUNNING
        or view.route_runner_id != runner_id
        or view.route_id is None
        or view.route_workspace_id is None
        or view.route_environment_ids is None
        or view.latest_epoch is None
        or view.pause is not None
        or view.decision is not None
        or holds_route(view, bindings)
    ):
        return None
    return BindingRecovery(
        chunk_id=lease.chunk_id,
        lease_id=lease.lease_id,
        route_id=view.route_id,
        epoch=view.latest_epoch,
        workspace_id=view.route_workspace_id,
        environment_ids=tuple(view.route_environment_ids),
        binding_ids=tuple(row.binding_id for row in identified),
    )


def unspawned_release_safe(view: ChunkState, runner_id: str, bindings: list[EnvBinding]) -> bool:
    if view.route_id is None and view.route_runner_id is None:
        return view.status == ChunkStatus.READY or view.status in TERMINAL_STATUSES
    return (
        view.route_id is not None
        and view.route_runner_id is not None
        and view.route_runner_id != runner_id
        and bool(view.route_environment_ids)
        and route_is_disjoint(view, bindings)
    )
