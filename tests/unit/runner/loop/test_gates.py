"""Runner-side human gates — the loop's gate paths (unit tier).

A runner-config gate submits a decision in place of a transition for an operator-gated
node, parking the chunk; a chunk parked on a resolved decision is advanced by recording
the resolving transition and continuing from the returned envelope."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.declaration_seeds import seed_git_commit_declaration
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeCheckRunner,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.judgement.check_runner import CheckOutcome
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.loop.steps import Advance, Fill, Pull
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkState
from winter_fleet.runner.node_steps.submissions import ApplyReply

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_running_lease(store: SqlAlchemyRunnerStore, *, node_id: str = "nd_build", node_name: str = "build"):
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id=node_id,
                node_name=node_name,
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(
        chunk_id="ch_1",
        environment_id="e1",
        workdir="/ws/e1",
        bound_at=_NOW,
        workspace_id="ws1",
        project_id="project-fixture",
    )


def test_runner_config_gate_buffers_a_decision_not_a_completion(tmp_path: Path):
    """A gated node's exited worker submits a decision (not a transition) and parks."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    seed_git_commit_declaration(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        environment_id="e1",
        repo="toy-api",
        branch="e1",
        commit="abc123",
        declared_at=_NOW,
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    wt = FakeWorktreeGit()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),  # worker exited
        worktree_git=wt,
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, gates=("build",)),
    )

    Advance(ctx).run()  # gated -> the declared commit is verified, a decision is buffered, no verdict elicited

    assert wt.verified_calls == [("file:///origins/toy-api.git", "e1", "abc123")]
    assert harness.judged == []  # the human judges — no verdict elicitation
    buffered = [b for b in store.pending_outbound() if b.kind == "decision.submitted"]
    assert len(buffered) == 1 and buffered[0].lease_id == "lease_1"
    assert hub.decisions_submitted == []  # not yet flushed
    assert store.active_lease_for_chunk("ch_1") is not None  # open until the flush parks it

    Pull(ctx).run()  # the flusher submits the decision and parks the chunk

    assert len(hub.decisions_submitted) == 1
    chunk_id, submission = hub.decisions_submitted[0]
    assert chunk_id == "ch_1" and submission.from_node_id == "nd_build" and submission.epoch == 1
    assert submission.artifacts[0].commit_hash == "abc123"
    assert store.active_lease_for_chunk("ch_1") is None  # lease closed (parked)
    assert store.held_environment_ids() == ["e1"]  # envs held while waiting_on_human


def test_runner_config_gate_runs_the_nodes_checks_and_buffers_their_results(tmp_path: Path):
    """The worker exit runs the gated node's `checks:` and the decision carries `(command, passed)`."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, checks=["green", "red"], requires_checks={"pass"}
    )
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        check_runner=FakeCheckRunner(
            {"green": CheckOutcome(passed=True, output_tail=""), "red": CheckOutcome(passed=False, output_tail="boom")}
        ),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, gates=("build",)),
    )

    Advance(ctx).run()
    Pull(ctx).run()

    assert harness.judged == []  # the harness is still never asked to judge
    [(_, submission)] = hub.decisions_submitted
    assert [(c.command, c.passed) for c in submission.check_results] == [("green", True), ("red", False)]


def test_gated_node_decision_elicited_exactly_once_while_flush_pending(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    seed_git_commit_declaration(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        environment_id="e1",
        repo="toy-api",
        branch="e1",
        commit="abc123",
        declared_at=_NOW,
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    wt = FakeWorktreeGit()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        worktree_git=wt,
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, gates=("build",)),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # decision already buffered -> the lease is skipped (pending_submission)

    buffered = [b for b in store.pending_outbound() if b.kind == "decision.submitted"]
    assert len(buffered) == 1
    assert len(wt.verified_calls) == 1  # not re-verified


def test_resolved_gate_is_advanced_by_the_resolving_transition(tmp_path: Path):
    """A held chunk whose gate the human resolved: the runner records the resolving
    transition and continues in place from the returned envelope."""
    store = _store(tmp_path)
    # A chunk parked at a gate: envs bound, no active lease.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,  # resolved, awaiting the resolving transition
        latest_epoch=1,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        decision=ChunkGate(
            decision_id="dec_1",
            node_id="nd_gate",
            epoch=1,
            resolved_choice="approve",
            transitioned=False,
        ),
    )
    # The resolving transition returns the next runner node to continue into.
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # the held-chunk poll picks up the resolved decision

    assert len(hub.completions) == 1
    chunk_id, submission = hub.completions[0]
    assert chunk_id == "ch_1"
    assert submission.decision_id == "dec_1"
    assert submission.choice == "approve"
    assert submission.epoch == 1
    assert submission.from_node_id == "nd_gate"
    # Continued in place: the next node was spawned in the warm environment.
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review"
    assert store.held_environment_ids() == ["e1"]


def test_resolved_gate_after_a_later_claim_submits_at_the_current_epoch(tmp_path: Path):
    """A decision opened at a landing epoch, with a claim since reserved a later one: the resolving
    transition is fenced at the current epoch yet still names the landing decision."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=2,
        route_runner_id="r1",
        decision=ChunkGate(
            decision_id="dec_1", node_id="nd_gate", epoch=1, resolved_choice="approve", transitioned=False
        ),
    )
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()

    _, submission = hub.completions[0]
    assert submission.epoch == 2
    assert submission.decision_id == "dec_1"


def test_unresolved_gate_keeps_waiting(tmp_path: Path):
    """A parked chunk whose decision is not yet resolved advances nothing."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.WAITING_ON_HUMAN,
        latest_epoch=1,
        route_runner_id="r1",
        decision=ChunkGate(
            decision_id="dec_1",
            node_id="nd_gate",
            epoch=1,
            resolved_choice=None,
            transitioned=False,
        ),
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Advance(ctx).run()

    assert hub.completions == []  # nothing to resolve yet
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.held_environment_ids() == ["e1"]  # still parked, envs held


def test_fill_leaves_a_resolved_gate_to_advance(tmp_path: Path):
    """FILL's interrupted-claim reconciler must not adopt a chunk parked on a resolved
    gate — its bound-env, no-active-lease shape matches what FILL's crash reconciler
    recovers, so it must skip and leave the resolving transition to ADVANCE."""
    store = _store(tmp_path)
    # A chunk parked at a gate the human just resolved: env bound, no active lease, RUNNING.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,  # resolved, awaiting the resolving transition
        latest_epoch=1,
        # The route is still live and held by THIS runner — the fact that makes a resolved
        # gate look exactly like an interrupted claim to the reconciler (route ours, RUNNING).
        route_runner_id="r1",
        decision=ChunkGate(
            decision_id="dec_1",
            node_id="nd_gate",
            epoch=1,
            resolved_choice="approve",
            transitioned=False,
        ),
    )
    # An envelope for the gate node exists — so an (incorrect) adopt would have something to
    # spawn; the guard must skip before ever reaching it.
    hub.envelopes["ch_1"] = make_envelope("ch_1", "approve-gate", node_id="nd_gate", choices=_CHOICES)
    hub.queue = []  # nothing new to fill — the reconciler is the only path that could act
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()  # the reconciler runs first; it must leave the resolved gate untouched

    assert harness.spawns == []  # no worker spawned on the human-judged node
    assert store.active_lease_for_chunk("ch_1") is None  # no fresh-epoch lease minted
    assert hub.claims == []  # the route was not re-claimed
    assert store.held_environment_ids() == ["e1"]  # env still held for the resolution

    # ADVANCE owns it: the resolving transition is recorded at the parked epoch.
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN, detail="deliver took over")]
    Advance(ctx).run()

    assert len(hub.completions) == 1
    _, submission = hub.completions[0]
    assert submission.decision_id == "dec_1" and submission.choice == "approve" and submission.epoch == 1


@pytest.mark.parametrize("gates", [("build",), ()], ids=["gated-locally", "ungated-locally"])
def test_a_fresh_claim_carries_on_its_visits_resolved_decision_without_spawning(tmp_path: Path, gates: tuple[str, ...]):
    """A chunk detached at a resolved gate and claimed afresh: FILL leaves the node unentered and ADVANCE
    submits the resolving transition at the claim's epoch, whatever this runner's own ``gates`` are."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES))
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=2,
        route_runner_id="r1",
        decision=ChunkGate(decision_id="dec_1", node_id="nd_build", epoch=1, resolved_choice="pass"),
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN, detail="deliver took over")]
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, gates=gates),
    )

    Fill(ctx).run()

    assert harness.spawns == []
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.held_environment_ids() == ["e1"]

    Advance(ctx).run()

    assert harness.spawns == []
    assert hub.decisions_submitted == []  # no second gate
    _, submission = hub.completions[0]
    assert (submission.decision_id, submission.choice, submission.epoch) == ("dec_1", "pass", 2)


def _gate_parked_chunk(*, status: ChunkStatus, route_runner_id: str | None, resolved_choice: str | None) -> ChunkState:
    return ChunkState(
        chunk_id="ch_1",
        status=status,
        latest_epoch=1,
        route_runner_id=route_runner_id,
        decision=ChunkGate(
            decision_id="dec_1",
            node_id="nd_gate",
            epoch=1,
            resolved_choice=resolved_choice,
            transitioned=False,
        ),
    )


@pytest.mark.parametrize(
    ("status", "resolved_choice"),
    [(ChunkStatus.WAITING_ON_HUMAN, None), (ChunkStatus.READY, "approve")],
    ids=["open-decision", "resolved-decision"],
)
def test_a_detached_gate_park_releases_its_envs_and_submits_nothing(
    tmp_path: Path, status: ChunkStatus, resolved_choice: str | None
):
    """A detach keeps the decision but drops the route: the park has nothing left to resolve here."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = _gate_parked_chunk(status=status, route_runner_id=None, resolved_choice=resolved_choice)
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert hub.completions == []
    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []


def test_a_gate_park_reassigned_to_another_runner_releases_its_envs(tmp_path: Path):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = _gate_parked_chunk(
        status=ChunkStatus.WAITING_ON_HUMAN, route_runner_id="r_other", resolved_choice=None
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert provider.released == ["e1"]


def test_a_stopped_gate_park_with_its_decision_present_releases_its_envs(tmp_path: Path):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = _gate_parked_chunk(status=ChunkStatus.STOPPED, route_runner_id="r1", resolved_choice="approve")
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert hub.completions == []
    assert provider.released == ["e1"]
