from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.lifecycle.model import InterruptedClaimMove, interrupted_claim_move
from winter_fleet.runner.lifecycle.route_binding import holds_route, route_is_disjoint
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.node_steps.chunk_state import ChunkState

_VIEW = ChunkState("ch", ChunkStatus.RUNNING, route_workspace_id="ws", route_environment_ids=["a", "b"])
_A = EnvBinding("ch", "a", "/a", datetime(2026, 1, 1, tzinfo=UTC), workspace_id="ws")
_B = replace(_A, environment_id="b")


def test_exact_route_requires_distinct_nonempty_sets() -> None:
    assert holds_route(_VIEW, [_B, _A])
    assert not holds_route(_VIEW, [_A, _A, _B])
    assert not holds_route(replace(_VIEW, route_environment_ids=["a", "b", "b"]), [_A, _B])
    assert not holds_route(replace(_VIEW, route_workspace_id=""), [_A, _B])
    assert not holds_route(replace(_VIEW, route_environment_ids=[]), [])
    assert not holds_route(_VIEW, [replace(_A, workspace_id=None), _B])


@pytest.mark.parametrize(
    ("view", "bindings", "expected"),
    [
        (_VIEW, [_A], False),
        (_VIEW, [replace(_A, environment_id="c")], True),
        (_VIEW, [replace(_A, workspace_id="other")], True),
        (replace(_VIEW, route_workspace_id=None), [_A], False),
        (replace(_VIEW, route_environment_ids=None), [_A], False),
        (replace(_VIEW, route_environment_ids=[]), [_A], True),
        (_VIEW, [], True),
        (replace(_VIEW, route_workspace_id=None), [], False),
        (replace(_VIEW, route_workspace_id=""), [_A], True),
        (replace(_VIEW, route_environment_ids=[""]), [_A], True),
        (_VIEW, [replace(_A, workspace_id=None)], False),
    ],
)
def test_disjoint_requires_proof(view: ChunkState, bindings: list[EnvBinding], expected: bool) -> None:
    assert route_is_disjoint(view, bindings) is expected


def test_interrupted_adopt_recovers_duplicate_local_binding() -> None:
    view = replace(_VIEW, route_runner_id="r")
    assert (
        interrupted_claim_move(view, runner_id="r", requeued=False, braked=False, bindings=[_A, _B, _B])
        is InterruptedClaimMove.RECOVER_MISMATCH
    )


def test_spawn_route_rejects_duplicate_local_bindings() -> None:
    ctx = Mock()
    ctx.chunk_views.get.return_value = replace(_VIEW, route_runner_id="r")
    ctx.stores.environments.bindings_for_chunk.return_value = [_A, _A, _B]
    ctx.identity.current.return_value.runner_id = "r"
    environments = [AcquiredEnvironment("a", "/a"), AcquiredEnvironment("b", "/b")]
    ctx.stores.environments.bindings_for_chunk.return_value = [_A, _B]
    assert Spawner(ctx).route_matches("ch", environments)
    ctx.stores.environments.bindings_for_chunk.return_value = [_A, _A, _B]
    assert not Spawner(ctx).route_matches("ch", environments)
