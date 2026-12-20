"""A shell visit owns the existing working directory but never joins the agent's lineage."""

from dataclasses import replace

from tests.support.declaration_seeds import buffer_completion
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
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.spawn import Environments, Spawner
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion


def test_sessionless_step_keeps_the_environment_and_agent_resume_target() -> None:
    hub = FakeHub()
    store = make_store("sqlite://")
    harness = FakeHarness(handle=WorkerHandle("agent-lineage", 123, "1", 123), verdict=None)
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), probe=FakeProbe(), harness=harness)
    now = ctx.clock.now()
    store.record_binding(
        chunk_id="ch", environment_id="e1", workdir="/ws/e1", bound_at=now, workspace_id="ws1", project_id="project"
    )
    store.set_route_token("ch", token="token", at=now)
    hub.chunks["ch"] = ChunkState(
        "ch", ChunkStatus.RUNNING, FIXTURE_RUNNER_ID, "route", ["e1"], "ws1", latest_epoch=1, project_id="project"
    )
    held = store.identified_held_bindings("ch")
    acquired = Environments(store.bindings_for_chunk("ch")).acquired
    agent = make_envelope("ch", "build", node_id="build", choices=[])
    Spawner(ctx).enter_node("ch", agent, acquired, via="claim")
    first = store.active_lease_for_chunk("ch")
    assert first is not None and first.session_id == "agent-lineage"
    Attempt(ctx, first).close(LeaseClosureReason.TRANSITIONED, now)
    check = make_envelope("ch", "check", node_id="check", choices=[], epoch=first.epoch)
    shell = replace(check, node=replace(check.node, mode="shell"))
    Spawner(ctx).enter_node("ch", shell, acquired, via="advance")
    visit = store.active_lease_for_chunk("ch")
    assert visit is not None and visit.harness_id is visit.session is None
    assert len(harness.spawns) == 1
    OutboundDrain(ctx).run()
    assert len(hub.push_facts_calls) == 2
    assert store.shell_phase(visit.lease_id) == "admitted"
    buffer_completion(
        ctx,
        visit,
        Completion(
            choice="pass",
            epoch=visit.epoch,
            lease_id=visit.lease_id,
            route_token="token",
            from_node_id=visit.node_id,
            artifacts=[],
        ),
        at=now,
    )
    resume = make_envelope("ch", "review", node_id="review", choices=[], epoch=visit.epoch, session=SessionMode.RESUME)
    hub.apply_responses = [ApplyReply(ApplyOutcome.NEXT, next_envelope=resume)]
    OutboundDrain(ctx).run()
    assert harness.resume_froms == [None, "agent-lineage"]
    assert store.identified_held_bindings("ch") == held
    assert not hub.releases
