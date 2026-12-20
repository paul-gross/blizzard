"""Compare a hub route with its locally held bindings."""

from collections.abc import Sequence

from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.node_steps.chunk_state import ChunkState


def holds_route(view: ChunkState, bindings: Sequence[EnvBinding]) -> bool:
    """The complete, distinct local binding is exactly the route."""
    ids = view.route_environment_ids
    local_ids = [binding.environment_id for binding in bindings]
    return (
        bool(view.route_workspace_id)
        and bool(ids)
        and all(ids)
        and bool(bindings)
        and all(binding.workspace_id == view.route_workspace_id for binding in bindings)
        and len(ids) == len(set(ids)) == len(local_ids) == len(set(local_ids))
        and set(ids) == set(local_ids)
    )


def route_is_disjoint(view: ChunkState, bindings: Sequence[EnvBinding]) -> bool:
    """Whether the available metadata proves no local binding belongs to the route."""
    if view.route_workspace_id is None or view.route_environment_ids is None:
        return False
    if any(binding.workspace_id is None for binding in bindings):
        return False
    return all(
        binding.workspace_id != view.route_workspace_id or binding.environment_id not in view.route_environment_ids
        for binding in bindings
    )
