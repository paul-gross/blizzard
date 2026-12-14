"""Sessionless shell visit over real runner repositories and a scriptable hub."""

from dataclasses import replace

from blizzard.foundation.chunk_status import ChunkStatus
from blizzard.runner.harness.adapter import WorkerHandle
from blizzard.runner.leases.model import Lease
from blizzard.runner.lifecycle.spawn import Environments, Spawner
from blizzard.runner.loop.context import LoopContext
from blizzard.runner.node_steps.chunk_state import ChunkState
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_envelope,
    make_store,
)


def mint(hub: FakeHub, *, retries: int = 1, url: str = "sqlite://") -> tuple[LoopContext, Lease]:
    store = make_store(url)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None),
    )
    store.record_binding(
        chunk_id="ch",
        environment_id="e1",
        workdir="/ws/e1",
        bound_at=ctx.clock.now(),
        workspace_id="ws1",
        project_id="project",
    )
    store.set_route_token("ch", token="token", at=ctx.clock.now())
    hub.chunks["ch"] = ChunkState(
        "ch", ChunkStatus.RUNNING, FIXTURE_RUNNER_ID, "route", ["e1"], "ws1", latest_epoch=1, project_id="project"
    )
    env = make_envelope("ch", "check", node_id="node", choices=[], retries_max=retries)
    hub.envelopes["ch"] = replace(env, node=replace(env.node, mode="shell"))
    Spawner(ctx).enter_node(
        "ch", hub.envelopes["ch"], Environments(store.bindings_for_chunk("ch")).acquired, via="test"
    )
    lease = store.active_lease_for_chunk("ch")
    assert lease is not None
    return ctx, lease
