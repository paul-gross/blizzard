"""A resumed worker receives the history held with its environment."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.runner.environments.provider import WorktreeTarget
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.loop.steps import Advance, Fill, Pull
from winter_fleet.runner.node_steps.submissions import ApplyReply


def test_resume_emits_the_unknown_history_recorded_at_binding(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, tzinfo=UTC)
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    target = WorktreeTarget("rp", "api", "acme", "api", "main", False, history="future-rule")
    provider = FakeProvider({"e1": "/ws/e1"}, repos={"e1": [("api", "git@github.com:acme/api.git")]})
    hub = FakeHub()
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=[("pass", "pass")],
        session=SessionMode.RESUME,
        session_source="build",
    )
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, repository_targets=(target,))]
    hub.claim_outcome = claimed_outcome("ch_1", envelope)
    first = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="s", pgid=100), verdict="pass"
    )
    Fill(make_context(store, hub=hub, provider=provider, harness=first, probe=FakeProbe(), clock=FixedClock(now))).run()
    assert store.held_targets("ch_1") == (target,)
    hub.envelopes["ch_1"] = envelope
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=envelope)]
    resumed = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t", pgid=200), verdict="pass"
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=resumed,
        probe=FakeProbe(),
        clock=FixedClock(now + timedelta(minutes=1)),
    )
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()
    assert resumed.resume_froms == ["sess-a"]
    assert "| repository acme/api base | `main` |" in resumed.spawns[0][1].prompt_prefix
    assert "| repository acme/api history | `future-rule` |" in resumed.spawns[0][1].prompt_prefix
