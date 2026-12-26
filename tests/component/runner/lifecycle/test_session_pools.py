"""Named session pools, resolution, and the lease stamps.

Component tier over a **real store**, doubles only at the hub/harness/provider/probe
seams — each phase's assertion reads back the *previous* phase's actually-recorded
lease. That is what makes the pool-head resolution and stamp inheritance provable
here at all."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import TypedDict, Unpack
from unittest.mock import Mock

import pytest
from sqlalchemy import update
from structlog.testing import capture_logs

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeTranscriptSource,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
    record_usage,
    with_harness_sets,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, EVENT_RECORDED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import HarnessSpawnError, WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.claude_code.transcript import ClaudeCodeTranscriptSource
from winter_fleet.runner.harness.harness_set import HarnessAssemblyKey, HarnessSet, HarnessSets, WorkerInvocation
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID
from winter_fleet.runner.harness.opencode.transcript.transcript_source import OpenCodeTranscriptSource
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource, TranscriptErrorFactory
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.leases.model import NewLease, WorkRefStamp
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.session import HarnessSelector, SessionResolver
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.steps import Advance, Fill, Pull
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope, GraphArtifact, ProducesSpec, RotateBounds
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion
from winter_fleet.runner.store.schema import leases

_NOW = datetime(2026, 7, 28, 12, 0, tzinfo=UTC)
_CHOICES = [("pass", "ok"), ("fail", "no")]


class _EnvelopeFields(TypedDict, total=False):
    produces: list[str | ProducesSpec] | None
    epoch: int
    session_source: str | None
    session_name: str | None
    session_model: list[str] | None
    session_harnesses: list[str] | None
    session_effort: str | None
    session_compaction_window: str | None
    session_rotate: RotateBounds | None
    checks: list[str] | None
    checks_cwd: str | None
    checks_timeout: int | None
    requires_checks: set[str] | None
    graph_artifacts: list[GraphArtifact] | None
    retries_max: int | None
    graph_name: str | None
    work_refs: list[dict[str, str]] | None


class _RotateFields(TypedDict, total=False):
    max_context_tokens: int | None
    max_transcript_bytes: int | None
    max_invocations: int | None


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _pooled(
    node_name: str,
    node_id: str,
    *,
    mode: SessionMode,
    model: list[str] | None = None,
    effort: str | None = None,
    compaction_window: str | None = None,
    pool: str = "code",
):
    """An envelope for a node referencing a named pool (`code` by default), in either mode."""
    return make_envelope(
        "ch_1",
        node_name,
        node_id=node_id,
        choices=_CHOICES,
        session=mode,
        session_source=pool,
        session_name=pool,
        session_model=model if model is not None else ["blizzard:basic"],
        session_effort=effort,
        session_compaction_window=compaction_window,
    )


def _ctx(store: SqlAlchemyRunnerStore, hub: FakeHub, provider: FakeProvider, harness: FakeHarness, *, minutes: int = 0):
    return make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(_NOW + timedelta(minutes=minutes)),
    )


# Pool resolution: `fresh:<name>` mints the head a later `resume:<name>` continues.


def test_a_fresh_named_member_mints_the_head_a_later_resume_member_continues(tmp_path: Path):
    """The core of the pool: `build` is `fresh:code`, `verify` is `resume:code`. The
    mint's session must be the one `verify` continues, even though `verify` has never run
    at its own node before — which is exactly what `resume:<node>` could not express."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = _pooled("build", "nd_build", mode=SessionMode.FRESH)
    verify_env = _pooled("verify", "nd_verify", mode=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-code-1", pid=100, process_start_time="t100", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, h1)).run()

    assert h1.resume_froms == [None]  # `fresh:code` always mints

    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=verify_env)]
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t200", pgid=200), verdict="pass"
    )
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()  # launches the detached elicitation
    Advance(ctx2).run()  # collects it — the fake pid reads dead by default
    Pull(ctx2).run()

    # `verify` continues the head `build` minted — a session it never ran at its own node.
    assert h2.resume_froms == ["sess-code-1"]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert (lease.node_name, lease.session_id, lease.session_name) == ("verify", "sess-code-1", "code")


@pytest.mark.parametrize("named", [False, True], ids=["plain", "named"])
def test_a_chunk_migrated_between_builders_and_a_node_that_acts_on_the_hub_opens_a_new_session_each_way(
    tmp_path: Path, named: bool
) -> None:
    """Every node is a resume, so only the change of access separates the sessions; the node after the return, whose
    access is the same, resumes."""
    store, hub, provider = _store(tmp_path), FakeHub(), FakeProvider({"e1": "/ws/e1"})
    pool = "code" if named else None

    def node(name: str, graph_id: str, *, acts_on_hub: bool = False) -> Envelope:
        env = make_envelope(
            "ch_1",
            name,
            node_id=f"nd_{graph_id}_{name}",
            choices=_CHOICES,
            session=SessionMode.RESUME,
            session_source=pool,
            session_name=pool,
            acts_on_hub=acts_on_hub,
        )
        return replace(env, graph_id=graph_id)

    entered = [
        node("build", "gr_builders"),
        node("operate", "gr_operators", acts_on_hub=True),
        node("build", "gr_builders"),
        node("verify", "gr_builders"),
    ]
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_builders", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", entered[0])
    first = FakeHarness(handle=WorkerHandle("sess-0", 100, "t0", 100), verdict="pass")
    Fill(_ctx(store, hub, provider, first)).run()
    resumed, held = [first.resume_froms], [store.active_lease_for_chunk("ch_1")]
    for step, (left, following) in enumerate(pairwise(entered), start=1):
        hub.envelopes["ch_1"] = left
        hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=following)]
        harness = FakeHarness(handle=WorkerHandle(f"sess-{step}", 100 + step, f"t{step}", 100 + step), verdict="pass")
        ctx = _ctx(store, hub, provider, harness, minutes=step)
        Advance(ctx).run()
        Advance(ctx).run()
        Pull(ctx).run()
        resumed.append(harness.resume_froms)
        held.append(store.active_lease_for_chunk("ch_1"))

    assert resumed == [[None], [None], [None], ["sess-2"]]
    assert [(lease.session_id, lease.acts_on_hub) for lease in held if lease is not None] == [
        ("sess-0", False),
        ("sess-1", True),
        ("sess-2", False),
        ("sess-2", False),
    ]


def test_an_empty_pool_falls_back_to_minting_rather_than_erroring(tmp_path: Path):
    """First arrival at a `resume:<name>` node with no pool yet — best-effort, like
    #115's resume target."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    env = _pooled("verify", "nd_verify", mode=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t", pgid=100), verdict="pass"
    )

    Fill(_ctx(store, hub, provider, harness)).run()

    assert harness.resume_froms == [None]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_name == "code"  # still stamps the pool


def test_re_entering_a_fresh_named_node_mints_a_new_head_and_the_lineage_stays_linear(tmp_path: Path):
    """A cyclic graph: build(`fresh:code`) → verify(`resume:code`) → build → verify.
    Two assertions: `fresh:<name>` is a **forced rotation point** (re-entry mints a
    second head), and the pool-member sequence stays **linear**, never forking."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = _pooled("build", "nd_build", mode=SessionMode.FRESH)
    verify_env = _pooled("verify", "nd_verify", mode=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-code-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, h1)).run()

    # build#1 -> verify#1
    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=verify_env)]
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t2", pgid=200), verdict="fail"
    )
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()
    Advance(ctx2).run()
    Pull(ctx2).run()

    # verify#1 fails -> back into build (`fresh:code`), which must MINT, not continue.
    hub.envelopes["ch_1"] = verify_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=build_env)]
    h3 = FakeHarness(
        handle=WorkerHandle(session_id="sess-code-2", pid=300, process_start_time="t3", pgid=300), verdict="pass"
    )
    ctx3 = _ctx(store, hub, provider, h3, minutes=2)
    Advance(ctx3).run()
    Advance(ctx3).run()
    Pull(ctx3).run()

    assert h3.resume_froms == [None]  # the forced rotation point

    # build#2 -> verify#2, which must continue the NEW head.
    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=verify_env)]
    h4 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=400, process_start_time="t4", pgid=400), verdict="pass"
    )
    ctx4 = _ctx(store, hub, provider, h4, minutes=3)
    Advance(ctx4).run()
    Advance(ctx4).run()
    Pull(ctx4).run()

    assert h4.resume_froms == ["sess-code-2"]

    # The whole traversal's pool sequence is linear — one head at a time, never a fork.
    pool_sessions = [
        lease.session_id for lease in sorted(_pool_leases(store, "ch_1", "code"), key=lambda lease: lease.created_at)
    ]
    assert pool_sessions == ["sess-code-1", "sess-code-1", "sess-code-2", "sess-code-2"]


def _pool_leases(store: SqlAlchemyRunnerStore, chunk_id: str, session_name: str):
    """Every lease this chunk minted into ``session_name``'s pool, oldest first."""
    from sqlalchemy import select

    from winter_fleet.runner.store import schema as s

    with store.engine.connect() as conn:  # a store-internal read, test-only
        rows = conn.execute(
            select(s.leases, s.lease_context.c.session_name)
            .join(s.lease_context, s.lease_context.c.lease_id == s.leases.c.lease_id)
            .where(s.leases.c.chunk_id == chunk_id)
            .where(s.lease_context.c.session_name == session_name)
            .where(s.leases.c.runner_id == FIXTURE_RUNNER_ID)
            .where(s.lease_context.c.runner_id == FIXTURE_RUNNER_ID)
        ).all()
    return list(rows)


def test_two_pools_in_one_chunk_keep_separate_heads(tmp_path: Path):
    """The shape adv-dwf declares: build(`resume:code`) → verify(`resume:verification`) →
    build. Verify mints its own head, and the loop-back into build resumes build's own
    prior session rather than the verify turns that ran in between."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = _pooled("build", "nd_build", mode=SessionMode.RESUME)
    verify_env = _pooled("verify", "nd_verify", mode=SessionMode.RESUME, pool="verification")

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-code-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, h1)).run()

    assert h1.resume_froms == [None]  # an empty pool — build mints `code`'s head

    # build -> verify: a different pool, also empty, so verify mints too.
    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=verify_env)]
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="sess-verify-1", pid=200, process_start_time="t2", pgid=200), verdict="fail"
    )
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()
    Advance(ctx2).run()
    Pull(ctx2).run()

    assert h2.resume_froms == [None]
    verify_lease = store.active_lease_for_chunk("ch_1")
    assert verify_lease is not None
    assert (verify_lease.session_id, verify_lease.session_name) == ("sess-verify-1", "verification")

    # verify fails -> build, which must resume `code`'s head, not the newer verify one.
    hub.envelopes["ch_1"] = verify_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=build_env)]
    h3 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=300, process_start_time="t3", pgid=300), verdict="pass"
    )
    ctx3 = _ctx(store, hub, provider, h3, minutes=2)
    Advance(ctx3).run()
    Advance(ctx3).run()
    Pull(ctx3).run()

    assert h3.resume_froms == ["sess-code-1"]
    assert [lease.session_id for lease in _pool_leases(store, "ch_1", "code")] == ["sess-code-1", "sess-code-1"]
    assert [lease.session_id for lease in _pool_leases(store, "ch_1", "verification")] == ["sess-verify-1"]


# Re-spawns join the pool (the retry regression the plan names).


def test_a_retry_at_a_pooled_node_becomes_the_head_a_later_member_continues(tmp_path: Path):
    """A `fresh:code` node fails and retries; the retry's session, not the failed first
    attempt's, is what the next `resume:code` member continues — without the retry
    stamping `session_name`, a later member would resume the **failed** attempt."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = _pooled("build", "nd_build", mode=SessionMode.FRESH)
    verify_env = _pooled("verify", "nd_verify", mode=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-attempt-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, h1)).run()

    # The first attempt produces no parseable verdict — a retry-consuming failure, which
    # re-spawns at the same node with a fresh session.
    hub.envelopes["ch_1"] = build_env
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="sess-attempt-2", pid=200, process_start_time="t2", pgid=200), verdict=None
    )
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()  # launches the detached elicitation
    Advance(ctx2).run()  # collects it, and the unparseable verdict retries at once

    retry_lease = store.active_lease_for_chunk("ch_1")
    assert retry_lease is not None
    assert retry_lease.session_id == "sess-attempt-2"
    # The retry joined the pool — this is the assertion the regression turns on.
    assert retry_lease.session_name == "code"

    # A later `resume:code` member continues the RETRY's session, not the failed first.
    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=verify_env)]
    h3 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=300, process_start_time="t3", pgid=300), verdict="pass"
    )
    ctx3 = _ctx(store, hub, provider, h3, minutes=2)
    Advance(ctx3).run()
    Advance(ctx3).run()
    Pull(ctx3).run()

    assert h3.resume_froms == ["sess-attempt-2"]


# The stamp describes the session, not the preference.


def test_a_mint_stamps_what_it_resolved(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    env = _pooled(
        "build",
        "nd_build",
        mode=SessionMode.FRESH,
        model=["blizzard:basic"],
        effort="medium",
        compaction_window="150000",
    )

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t", pgid=100), verdict="pass"
    )
    harness.resolved_model = "sonnet"

    Fill(_ctx(store, hub, provider, harness)).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert (lease.resolved_model, lease.resolved_effort) == ("sonnet", "medium")
    assert lease.resolved_compaction_window == "150000"
    # And the mint carried them to the harness.
    assert harness.spawn_model_effort == [("sonnet", "medium")]
    assert harness.spawn_compaction_windows == ["150000"]


def test_a_bare_resume_node_entered_after_a_pooled_one_stamps_the_pools_model(tmp_path: Path):
    """The case that makes stamp-inheritance load-bearing: a node carrying a bare
    `resume:` (no pool, no declaration) that resumes the `code` pool's session —
    stamping the fresh preference would switch models and misattribute spend."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = _pooled(
        "build",
        "nd_build",
        mode=SessionMode.FRESH,
        model=["blizzard:basic"],
        effort="medium",
        compaction_window="150000",
    )
    # Bare `resume` — belongs to no pool and declares nothing.
    retro_env = make_envelope("ch_1", "retrospective", node_id="nd_retro", choices=_CHOICES, session=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-code-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    h1.resolved_model = "sonnet"
    Fill(_ctx(store, hub, provider, h1)).run()
    original = store.active_lease_for_chunk("ch_1")
    assert original is not None
    assert (original.resolved_model, original.resolved_effort, original.resolved_compaction_window) == (
        "sonnet",
        "medium",
        "150000",
    )

    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=retro_env)]
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )
    # A fresh resolution at `retrospective` would produce the runner default…
    h2.resolved_model = "opus"
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()
    Advance(ctx2).run()
    Pull(ctx2).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "retrospective"
    assert lease.session_id == "sess-code-1"  # it resumed the pool's session
    # …but the stamp is the SESSION's, inherited — not the fresh preference.
    assert (lease.resolved_model, lease.resolved_effort) == ("sonnet", "medium")
    assert lease.resolved_compaction_window == "150000"
    # The inherited session model reaches the harness on the resume.
    assert h2.spawn_model_effort == [("sonnet", "medium")]
    assert h2.spawn_compaction_windows == ["150000"]


def test_resumed_session_keeps_its_stamp_for_judgement_and_lost_judgement_relaunch(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    first = _pooled("build", "nd_build", mode=SessionMode.FRESH, effort="medium", compaction_window="150000")
    resumed = make_envelope("ch_1", "verify", node_id="nd_verify", choices=_CHOICES, session=SessionMode.RESUME)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", first)
    mint = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    mint.resolved_model = "sonnet"
    Fill(_ctx(store, hub, provider, mint)).run()
    original = store.active_lease_for_chunk("ch_1")
    assert original is not None
    stamp = (original.resolved_model, original.resolved_effort, original.resolved_compaction_window)
    assert stamp == ("sonnet", "medium", "150000")

    hub.envelopes["ch_1"] = first
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=resumed)]
    next_harness = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )
    next_harness.resolved_model = "opus"
    ctx = _ctx(store, hub, provider, next_harness, minutes=1)
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == original.session_id
    assert (lease.resolved_model, lease.resolved_effort, lease.resolved_compaction_window) == stamp
    assert next_harness.spawn_model_effort == [stamp[:2]]
    assert next_harness.spawn_compaction_windows == [stamp[2]]

    # The resumed worker exits; a lost judge is launched again under the same lease.
    hub.envelopes["ch_1"] = resumed
    next_harness.judge_output = ""
    next_harness.resolved_model = "another-default"
    Advance(ctx).run()
    Advance(ctx).run()
    standing = store.in_flight_elicitation(lease.lease_id, lease.epoch)
    assert standing is not None and standing.relaunch_count == 1
    # One judgement for the first node, followed by launch and relaunch for the resume.
    assert next_harness.judge_model_effort[-2:] == [stamp[:2], stamp[:2]]
    assert next_harness.judge_compaction_windows[-2:] == [stamp[2], stamp[2]]


@pytest.mark.parametrize("mode", ["bare", "named", "rotated", "fresh"])
def test_hub_advanced_runner_entry_resolves_its_declared_session(tmp_path: Path, mode: str):
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    first = _pooled("build", "nd_build", mode=SessionMode.FRESH, effort="medium")
    if mode == "bare":
        next_node = make_envelope("ch_1", "retro", node_id="nd_retro", choices=_CHOICES, session=SessionMode.RESUME)
    else:
        next_node = make_envelope(
            "ch_1",
            "retro",
            node_id="nd_retro",
            choices=_CHOICES,
            session=SessionMode.FRESH if mode == "fresh" else SessionMode.RESUME,
            session_source="code",
            session_name="code",
            session_model=["blizzard:basic"],
            session_effort="high",
            session_rotate=_rotate(max_invocations=0) if mode == "rotated" else None,
        )
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", first)
    initial = FakeHarness(
        handle=WorkerHandle(session_id="sess-build", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    initial.resolved_model = "sonnet"
    Fill(_ctx(store, hub, provider, initial)).run()
    prior = store.active_lease_for_chunk("ch_1")
    assert prior is not None
    if mode == "rotated":
        record_usage(
            store,
            lease_id=prior.lease_id,
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=prior.epoch,
            generation=1,
            sample=UsageSample(
                kind="spawn",
                model="sonnet",
                input_tokens=1,
                output_tokens=0,
                cache_read_tokens=0,
                cache_create_tokens=0,
                cost_usd=None,
            ),
            recorded_at=_NOW,
        )
    hub.queue = []
    hub.envelopes["ch_1"] = first
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    middle = _ctx(store, hub, provider, initial, minutes=1)
    Advance(middle).run()
    Advance(middle).run()
    Pull(middle).run()
    assert store.active_lease_for_chunk("ch_1") is None
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=prior.epoch + 2,
    )
    hub.envelopes["ch_1"] = next_node
    next_harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-next", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )
    next_harness.resolved_model = "sonnet"
    ctx = _ctx(store, hub, provider, next_harness, minutes=2)
    Fill(ctx).run()
    assert next_harness.spawns == []  # recovery must leave the node entry to ADVANCE
    Advance(ctx).run()
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "retro"
    if mode in ("bare", "named"):
        assert lease.session_id == prior.session_id == "sess-build"
        assert next_harness.resume_froms == ["sess-build"]
        assert (lease.resolved_model, lease.resolved_effort) == ("sonnet", "medium")
        assert store.boundary(lease.lease_id, 1, "resume") is not None
    else:
        assert next_harness.resume_froms == [None]
        assert lease.session_id == "sess-next"
        assert lease.resolved_model == "sonnet"
        assert store.boundary(lease.lease_id, 1, "spawn") is not None


def test_rebound_claim_with_same_clock_instant_adopts_despite_old_lease(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    old = _pooled("build", "nd_build", mode=SessionMode.FRESH)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", old)
    first = FakeHarness(
        handle=WorkerHandle(session_id="old", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, first)).run()
    previous = store.active_lease_for_chunk("ch_1")
    assert previous is not None
    store.record_closure(
        lease_id=previous.lease_id, chunk_id="ch_1", node_id="nd_build", reason="released", closed_at=_NOW
    )
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e2", workdir="/ws/e2", bound_at=_NOW, workspace_id="ws1")
    hub.queue = []
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e2"],
        latest_epoch=previous.epoch + 1,
    )
    hub.envelopes["ch_1"] = old
    recovered = FakeHarness(
        handle=WorkerHandle(session_id="new", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, recovered)).run()
    assert recovered.resume_froms == [None]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == "new"


@pytest.mark.parametrize("cause", ["paused", "crashed"])
def test_adopting_after_a_self_loop_transition_enters_the_node_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
):
    """build(`resume:code`) → build, left lease-less by a chunk pause or by a crash after the
    closure: the adopt is a node entry, so it continues the `code` session."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build = _pooled("build", "nd_build", mode=SessionMode.RESUME)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build)
    first = FakeHarness(
        handle=WorkerHandle(session_id="sess-code", pid=100, process_start_time="t1", pgid=100), verdict="fail"
    )
    Fill(_ctx(store, hub, provider, first)).run()
    prior = store.active_lease_for_chunk("ch_1")
    assert prior is not None
    hub.queue = []
    hub.envelopes["ch_1"] = build
    if cause == "paused":
        hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=build)]
        submit = hub.submit_completion

        def pause_as_the_step_completes(chunk_id: str, completion: Completion) -> ApplyReply:
            hub.chunks[chunk_id] = ChunkState(
                chunk_id=chunk_id,
                status=ChunkStatus.PAUSED,
                route_runner_id="r1",
                route_workspace_id="ws1",
                route_environment_ids=["e1"],
                latest_epoch=prior.epoch,
            )
            return submit(chunk_id, completion)

        monkeypatch.setattr(hub, "submit_completion", pause_as_the_step_completes)
        middle = _ctx(store, hub, provider, first, minutes=1)
        Advance(middle).run()  # launches the detached elicitation
        Advance(middle).run()  # collects it
        Pull(middle).run()
    else:
        store.record_closure(
            lease_id=prior.lease_id,
            chunk_id="ch_1",
            node_id="nd_build",
            reason=LeaseClosureReason.TRANSITIONED,
            closed_at=_NOW,
        )
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.closure_reason(prior.lease_id) == LeaseClosureReason.TRANSITIONED
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=prior.epoch,
    )
    again = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )

    with capture_logs() as logs:
        Fill(_ctx(store, hub, provider, again, minutes=2)).run()

    assert "adopting held claim — entering its current node" in [entry["event"] for entry in logs]
    assert again.resume_froms == ["sess-code"]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and (lease.node_name, lease.session_id) == ("build", "sess-code")


def test_adopting_after_a_failed_attempt_at_the_same_node_mints_fresh(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build = _pooled("build", "nd_build", mode=SessionMode.RESUME)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build)
    first = FakeHarness(
        handle=WorkerHandle(session_id="sess-code", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, first)).run()
    prior = store.active_lease_for_chunk("ch_1")
    assert prior is not None
    store.record_closure(
        lease_id=prior.lease_id,
        chunk_id="ch_1",
        node_id="nd_build",
        reason=LeaseClosureReason.FAILED,
        closed_at=_NOW,
    )
    hub.queue = []
    hub.envelopes["ch_1"] = build
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=prior.epoch,
    )
    again = FakeHarness(
        handle=WorkerHandle(session_id="sess-new", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )

    Fill(_ctx(store, hub, provider, again, minutes=1)).run()

    assert again.resume_froms == [None]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == "sess-new"


def test_a_lease_predating_the_stamps_inherits_unknown_rather_than_a_guess(tmp_path: Path):
    """A session first spawned before the stamps existed reads NULL — *unknown*. Both
    consumers decline to guess, so the resume inherits `None` rather than substituting a
    default it would then present as the fact of what the session ran."""
    store = _store(tmp_path)
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES, session=SessionMode.FRESH)
    resume_env = make_envelope("ch_1", "verify", node_id="nd_verify", choices=_CHOICES, session=SessionMode.RESUME)

    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    h1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, provider, h1)).run()
    # Simulate a pre-#144 lease: blank the stamps the mint just wrote.
    _blank_stamps(store, "ch_1")

    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=resume_env)]
    h2 = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=200, process_start_time="t2", pgid=200), verdict="pass"
    )
    ctx2 = _ctx(store, hub, provider, h2, minutes=1)
    Advance(ctx2).run()
    Advance(ctx2).run()
    Pull(ctx2).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert (lease.resolved_model, lease.resolved_effort) == (None, None)
    assert lease.resolved_compaction_window is None
    assert h2.spawn_model_effort == [(None, None)]
    assert h2.spawn_compaction_windows == [None]


def _mint_lease(tmp_path: Path, **envelope_kwargs: Unpack[_EnvelopeFields]):
    store = _store(tmp_path)
    hub = FakeHub()
    env = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session=SessionMode.FRESH, **envelope_kwargs
    )
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, FakeProvider({"e1": "/ws/e1"}), harness)).run()
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    return lease


def test_a_mint_records_the_graph_name_and_labelled_work_refs(tmp_path: Path) -> None:
    lease = _mint_lease(
        tmp_path,
        graph_name="advanced",
        work_refs=[{"source": "gh", "ref": "42", "label": "acme#42"}, {"source": "gone", "ref": "1"}],
    )

    assert lease.graph_name == "advanced"
    assert lease.work_refs == (WorkRefStamp("gh", "42", "acme#42"), WorkRefStamp("gone", "1", None))


def test_a_mint_with_no_work_refs_reads_back_an_empty_tuple(tmp_path: Path) -> None:
    lease = _mint_lease(tmp_path, graph_name="advanced")

    assert lease.graph_name == "advanced"
    assert lease.work_refs == ()


def test_a_mint_from_an_envelope_without_a_graph_name_reads_back_none(tmp_path: Path) -> None:
    assert _mint_lease(tmp_path).graph_name is None


def test_a_lease_minted_before_the_columns_reads_graph_name_and_work_refs_as_unknown(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hub = FakeHub()
    env = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        graph_name="advanced",
        work_refs=[{"source": "gh", "ref": "1"}],
    )
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-1", pid=100, process_start_time="t1", pgid=100), verdict="pass"
    )
    Fill(_ctx(store, hub, FakeProvider({"e1": "/ws/e1"}), harness)).run()
    _blank_stamps(store, "ch_1")

    lease = store.active_lease_for_chunk("ch_1")

    assert lease is not None
    assert (lease.graph_name, lease.work_refs) == (None, None)


def _blank_stamps(store: SqlAlchemyRunnerStore, chunk_id: str) -> None:
    from sqlalchemy import update

    from winter_fleet.runner.store import schema as s

    with store.engine.begin() as conn:  # a store-internal write, test-only
        conn.execute(
            update(s.lease_context)
            .where(s.lease_context.c.chunk_id == chunk_id)
            .where(s.lease_context.c.runner_id == FIXTURE_RUNNER_ID)
            .values(
                session_name=None,
                resolved_model=None,
                resolved_effort=None,
                resolved_compaction_window=None,
                graph_name=None,
                work_refs=None,
            )
        )


# Rotation: a head is resumed only while every readable declared
# threshold is under bound AND its stamped model matches; an unreadable signal is not a breach.


def _rotate(**bounds: Unpack[_RotateFields]):
    return RotateBounds(**bounds)


def _bounded(mode: SessionMode, rotate: RotateBounds | None = None, model: list[str] | None = None):
    return make_envelope(
        "ch_1",
        "verify",
        node_id="nd_verify",
        choices=_CHOICES,
        session=mode,
        session_source="code",
        session_name="code",
        session_model=model if model is not None else ["blizzard:basic"],
        session_rotate=rotate,
    )


def _seed_head(
    store: SqlAlchemyRunnerStore,
    *,
    session_id: str = "sess-head",
    model: str | None = "sonnet",
    harness_id: str = CLAUDE_CODE_HARNESS_ID,
) -> str:
    """A pool head for `code` — a session-bearing lease stamping the pool name."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_head",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                session_name="code",
                resolved_model=model,
                resolved_effort="medium",
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_head",
        pid=1,
        process_start_time="t",
        session=SessionReference(harness_id, session_id),
        spawned_at=_NOW,
    )
    return session_id


def _seed_usage(
    store: SqlAlchemyRunnerStore, *, kind: UsageKind = "spawn", generation: int = 1, tokens: int = 0
) -> None:
    record_usage(
        store,
        lease_id="lease_head",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        generation=generation,
        sample=UsageSample(
            kind=kind,
            model="sonnet",
            input_tokens=tokens,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=None,
        ),
        recorded_at=_NOW + timedelta(seconds=generation),
    )


def _resolve(
    store: SqlAlchemyRunnerStore,
    envelope: Envelope,
    *,
    transcript_source: IHarnessTranscriptSource | None = None,
    resolved_model: str = "sonnet",
):
    """Run the node-entry resolver against a seeded store; returns the resume target."""
    harness = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=9, process_start_time="t", pgid=9),
        verdict="pass",
        transcript_source=transcript_source,
    )
    harness.resolved_model = resolved_model
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
    )
    target = ctx.sessions.resolve_resume("ch_1", envelope.node, "/ws/e1")
    return target.session.session_id if target.session is not None else None


def test_a_head_under_every_declared_bound_is_resumed(tmp_path: Path):
    store = _store(tmp_path)
    head = _seed_head(store)
    _seed_usage(store, tokens=10)
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=1000, max_invocations=10))
    source = FakeTranscriptSource(context_tokens_by_session={head: 10})

    assert _resolve(store, env, transcript_source=source) == head


def test_a_declaration_with_no_rotate_block_bounds_nothing(tmp_path: Path):
    store = _store(tmp_path)
    head = _seed_head(store)
    for generation in range(1, 20):
        _seed_usage(store, generation=generation, tokens=10_000_000)

    assert _resolve(store, _bounded(SessionMode.RESUME)) == head


@pytest.mark.parametrize(
    ("tokens", "bound", "resumed"),
    [(99, 100, True), (100, 100, True), (101, 100, False)],
    ids=["under", "at", "over"],
)
def test_max_context_tokens_fires_strictly_over_the_bound(tmp_path: Path, tokens: int, bound: int, resumed: bool):
    """At the bound is still under it — a threshold is a ceiling, not a trigger point."""
    store = _store(tmp_path)
    head = _seed_head(store)
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=bound))
    source = FakeTranscriptSource(context_tokens_by_session={head: tokens})

    assert _resolve(store, env, transcript_source=source) == (head if resumed else None)


@pytest.mark.parametrize(("bound", "resumed"), [(100, False), (102, True)])
def test_opencode_context_rotates_or_resumes_pool_head(tmp_path: Path, bound: int, resumed: bool):
    store = _store(tmp_path)
    head = _seed_head(store, harness_id=OPENCODE_HARNESS_ID)
    raw = json.dumps(
        {
            "info": {"id": head},
            "messages": [
                {
                    "info": {
                        "id": "msg",
                        "sessionID": head,
                        "role": "assistant",
                        "tokens": {"input": 1, "output": 2, "reasoning": 0, "cache": {"read": 100, "write": 0}},
                    },
                    "parts": [],
                }
            ],
        }
    )

    class Exporter:
        def export(self, session_id: str) -> str:
            assert session_id == head
            return raw

    source = OpenCodeTranscriptSource(Exporter(), TranscriptErrorFactory(get_logger("test")))
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=bound))
    harness = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=9, process_start_time="t", pgid=9), verdict="pass"
    )
    harness.resolved_model = "sonnet"
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
    )
    registry = HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    ctx = replace(ctx, sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True))
    target = ctx.sessions.resolve_resume("ch_1", env.node, "/ws/e1")
    assert (target.session.session_id if target.session else None) == (head if resumed else None)


def test_opencode_rotation_reads_growth_after_resume_boundary(tmp_path: Path):
    store = _store(tmp_path)
    head = _seed_head(store, harness_id=OPENCODE_HARNESS_ID)

    class Exporter:
        tokens = 50

        def export(self, session_id: str) -> str:
            return json.dumps(
                {
                    "info": {"id": session_id},
                    "messages": [
                        {
                            "info": {
                                "id": "msg",
                                "sessionID": session_id,
                                "role": "assistant",
                                "tokens": {
                                    "input": self.tokens,
                                    "output": 1,
                                    "reasoning": 0,
                                    "cache": {"read": 0, "write": 0},
                                },
                            },
                            "parts": [],
                        }
                    ],
                }
            )

    exporter = Exporter()
    source = OpenCodeTranscriptSource(exporter, TranscriptErrorFactory(get_logger("test")))
    harness = FakeHarness(
        handle=WorkerHandle(session_id="unused", pid=9, process_start_time="t", pgid=9), verdict="pass"
    )
    harness.resolved_model = "sonnet"
    registry = HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    resolver = SessionResolver(leases=store, harnesses=registry, transcripts_wired=True)
    node = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=100)).node

    assert source.tail_position(head, spawn_cwd=None) is not None
    assert resolver.resolve_resume("ch_1", node, "/ws/e1").session == SessionReference(OPENCODE_HARNESS_ID, head)
    assert source.tail_position(head, spawn_cwd=None) is not None
    exporter.tokens = 200
    assert resolver.resolve_resume("ch_1", node, "/ws/e1").session is None
    exporter.tokens = 50
    assert resolver.resolve_resume("ch_1", node, "/ws/e1").session == SessionReference(OPENCODE_HARNESS_ID, head)


def test_the_context_bound_reads_the_transcript_not_the_usage_facts(tmp_path: Path):
    """A usage fact carries one invocation's cumulative tokens, far above the context the
    session holds; the bound reads the transcript's context size, so a head whose usage
    is past the bound but whose context is under it still resumes."""
    store = _store(tmp_path)
    head = _seed_head(store)
    _seed_usage(store, tokens=246_000_000)  # over the bound, and must not be what is compared
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=1_000_000))
    source = FakeTranscriptSource(context_tokens_by_session={head: 680_409})

    assert _resolve(store, env, transcript_source=source) == head
    assert source.context_tokens_calls == [head]


def test_pool_rotation_reads_retained_head_transcript_after_set_replacement(tmp_path: Path) -> None:
    store = _store(tmp_path)
    head = _seed_head(store)
    old_source = FakeTranscriptSource(context_tokens_by_session={head: 101})
    new_source = FakeTranscriptSource(context_tokens_by_session={head: 1})
    handle = WorkerHandle(session_id=head, pid=1, process_start_time="t", pgid=1)
    old_harness = FakeHarness(handle=handle, verdict=None, transcript_source=old_source)
    new_harness = FakeHarness(handle=handle, verdict=None, transcript_source=new_source)
    new_harness.resolved_model = "sonnet"
    old_registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=old_harness, transcript_source=old_source)}
    )
    new_registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=new_harness, transcript_source=new_source)}
    )
    old = Mock(spec=HarnessSet, health=None, registry=old_registry)
    new = Mock(spec=HarnessSet, health=None, registry=new_registry, versions=None)
    sets = HarnessSets(Mock(side_effect=[old, new]))
    sets.select(HarnessAssemblyKey((1,)))
    sets.retain(WorkerInvocation("lease_head", 1))
    sets.select(HarnessAssemblyKey((2,)))
    ctx = _ctx(store, FakeHub(), FakeProvider({"e1": "/ws/e1"}), old_harness, minutes=1)
    ctx = with_harness_sets(ctx, sets)
    envelope = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=100))

    _enter(ctx, envelope)
    assert new_harness.resume_froms == [None]
    assert old_source.context_tokens_calls == [head]
    assert new_source.context_tokens_calls == []


@pytest.mark.parametrize(
    ("invocations", "bound", "resumed"),
    [(2, 3, True), (3, 3, True), (4, 3, False)],
    ids=["under", "at", "over"],
)
def test_max_invocations_counts_harness_invocations_not_node_steps(
    tmp_path: Path, invocations: int, bound: int, resumed: bool
):
    """Every `usage_facts` row counts toward the bound, whatever its kind — here `spawn`
    and `judge` rows alike."""
    store = _store(tmp_path)
    head = _seed_head(store)
    for generation in range(1, invocations + 1):
        _seed_usage(store, kind="judge" if generation % 2 else "spawn", generation=generation)
    env = _bounded(SessionMode.RESUME, _rotate(max_invocations=bound))

    assert _resolve(store, env) == (head if resumed else None)


@pytest.mark.parametrize(
    ("size", "bound", "resumed"),
    [(99, 100, True), (100, 100, True), (101, 100, False)],
    ids=["under", "at", "over"],
)
def test_max_transcript_bytes_fires_strictly_over_the_bound(tmp_path: Path, size: int, bound: int, resumed: bool):
    store = _store(tmp_path)
    head = _seed_head(store)
    env = _bounded(SessionMode.RESUME, _rotate(max_transcript_bytes=bound))
    transcript_source = FakeTranscriptSource(sizes_by_session={head: size})

    assert _resolve(store, env, transcript_source=transcript_source) == (head if resumed else None)


def test_an_unreadable_context_signal_is_not_a_breach(tmp_path: Path):
    """A head whose transcript cannot be read — not yet written, or gone — measures `None`.
    Reading that as 0 would be right by accident; reading it as a breach would make every
    freshly minted head instantly ineligible. A harness with no source scripted at all
    (the default) is the same case, and so is a runner wired without one."""
    store = _store(tmp_path)
    head = _seed_head(store)
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=1))

    assert _resolve(store, env, transcript_source=FakeTranscriptSource(context_tokens_by_session={})) == head
    assert _resolve(store, env) == head


def test_an_unreadable_transcript_size_is_not_a_breach(tmp_path: Path):
    """A session absent from the source's map (or a harness with no transcript source
    scripted at all, the default) reads its size as `None` — *not measured*, exactly
    like a missing file — never a zero that would make the threshold silently inert."""
    store = _store(tmp_path)
    head = _seed_head(store)
    env = _bounded(SessionMode.RESUME, _rotate(max_transcript_bytes=1))

    assert _resolve(store, env, transcript_source=FakeTranscriptSource(sizes_by_session={})) == head
    assert _resolve(store, env) == head


def test_model_drift_rotates_even_with_every_threshold_under_bound(tmp_path: Path):
    """A resolved model differing from the head's stamped one rotates the head, with every
    threshold still under bound — a resume never crosses models."""
    store = _store(tmp_path)
    _seed_head(store, model="sonnet")
    _seed_usage(store, tokens=1)
    env = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=1_000_000, max_invocations=1000))

    assert _resolve(store, env, resolved_model="opus") is None


def test_no_drift_when_the_resolved_model_still_matches_the_stamp(tmp_path: Path):
    store = _store(tmp_path)
    head = _seed_head(store, model="sonnet")

    assert _resolve(store, _bounded(SessionMode.RESUME), resolved_model="sonnet") == head


def _rotation_rig(tmp_path: Path, *, owner_model: str = "opus"):
    """A breached `other`-owned head beside the default harness; returns the store, ctx, both harnesses."""
    store = _store(tmp_path)
    _seed_head(store, model="sonnet")
    with store.engine.begin() as conn:
        conn.execute(update(leases).where(leases.c.runner_id == FIXTURE_RUNNER_ID).values(harness_id="other"))
    default = FakeHarness(
        handle=WorkerHandle(session_id="default", pid=100, process_start_time="default", pgid=100), verdict="pass"
    )
    other = FakeHarness(
        handle=WorkerHandle(session_id="rotated", pid=200, process_start_time="other", pgid=200), verdict="pass"
    )
    other.resolved_model = owner_model
    registry = HarnessRegistry(
        {
            "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "other": HarnessBinding(adapter=other, transcript_source=other.transcript_source()),
        }
    )
    ctx = _ctx(store, FakeHub(), FakeProvider({"e1": "/ws/e1"}), default, minutes=1)
    ctx = replace(
        ctx,
        harnesses=registry,
        harness_selector=HarnessSelector(registry),
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
    )
    return store, ctx, default, other


def _enter(ctx: LoopContext, envelope: Envelope) -> None:
    Spawner(ctx).enter_node("ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test")


def test_spawn_retains_before_identity_and_close_releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, ctx, _, _ = _rotation_rig(tmp_path)
    old = Mock(spec=HarnessSet, health=None, registry=ctx.harnesses, versions=None)
    new = Mock(spec=HarnessSet, health=None, registry=Mock())
    sets = HarnessSets(Mock(side_effect=[old, new]))
    sets.select(HarnessAssemblyKey((1,)))
    ctx = with_harness_sets(ctx, sets)
    await_identity = WorkerHandle.await_identity

    def replace_while_pending(handle: WorkerHandle, timeout: float) -> WorkerHandle:
        lease = store.active_lease_for_chunk("ch_1")
        assert lease is not None
        assert sets.lookup(WorkerInvocation(lease.lease_id, 1)) is old
        sets.select(HarnessAssemblyKey((2,)))
        return await_identity(handle, timeout)

    monkeypatch.setattr(WorkerHandle, "await_identity", replace_while_pending)
    _enter(ctx, _bounded(SessionMode.RESUME, model=["blizzard:basic"]))
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    key = WorkerInvocation(lease.lease_id, 1)
    assert sets.lookup(key) is old
    assert ctx.harnesses_for_lease(lease.lease_id) is old.registry
    Attempt(ctx, lease).close(LeaseClosureReason.FAILED, _NOW)
    assert sets.find(key) is None


def test_failed_identity_releases_provisional_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, ctx, default, _ = _rotation_rig(tmp_path)
    monkeypatch.setattr(default, "_identity_failures_remaining", 1)
    old = Mock(spec=HarnessSet, health=None, registry=ctx.harnesses, versions=None)
    sets = HarnessSets(Mock(return_value=old))
    sets.select(HarnessAssemblyKey((1,)))
    ctx = with_harness_sets(ctx, sets)

    with pytest.raises(HarnessSpawnError):
        _enter(ctx, _bounded(SessionMode.RESUME, model=["blizzard:basic"]))
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert sets.find(WorkerInvocation(lease.lease_id, 1)) is None


def test_cancelled_identity_releases_provisional_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, ctx, _, _ = _rotation_rig(tmp_path)
    old = Mock(spec=HarnessSet, health=None, registry=ctx.harnesses, versions=None)
    sets = HarnessSets(Mock(return_value=old))
    sets.select(HarnessAssemblyKey((1,)))
    ctx = with_harness_sets(ctx, sets)

    def cancel(_handle: WorkerHandle, _timeout: float) -> WorkerHandle:
        raise KeyboardInterrupt

    monkeypatch.setattr(WorkerHandle, "await_identity", cancel)
    with pytest.raises(KeyboardInterrupt):
        _enter(ctx, _bounded(SessionMode.RESUME, model=["blizzard:basic"]))
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert sets.find(WorkerInvocation(lease.lease_id, 1)) is None


def test_rotation_with_no_authored_set_mints_under_the_runner_default(tmp_path: Path):
    """A rotated replacement is a fresh mint: with no authored set it takes the runner default, not the head's owner."""
    store, ctx, default, other = _rotation_rig(tmp_path)

    _enter(ctx, _bounded(SessionMode.RESUME, model=["blizzard:basic"]))

    assert other.spawn_model_effort == []
    assert default.resume_froms == [None]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session == SessionReference("claude_code", "default")


def test_rotation_mints_under_the_first_member_when_the_owner_left_the_set(tmp_path: Path):
    _, ctx, default, other = _rotation_rig(tmp_path)
    envelope = replace(
        _bounded(SessionMode.RESUME, model=["blizzard:basic"]),
        node=replace(_bounded(SessionMode.RESUME, model=["blizzard:basic"]).node, session_harnesses=["claude_code"]),
    )

    _enter(ctx, envelope)

    assert other.spawn_model_effort == []
    assert default.resume_froms == [None]


def test_rotation_stays_on_the_owner_when_it_is_the_sets_sole_member(tmp_path: Path):
    _, ctx, default, other = _rotation_rig(tmp_path)
    base = _bounded(SessionMode.RESUME, model=["blizzard:basic"])
    envelope = replace(base, node=replace(base.node, session_harnesses=["other"]))

    _enter(ctx, envelope)

    assert default.spawns == []
    assert other.resume_froms == [None]
    assert other.spawn_model_effort == [("opus", None)]


def test_rotation_escalates_when_no_set_member_qualifies(tmp_path: Path):
    store, ctx, default, other = _rotation_rig(tmp_path)
    base = _bounded(SessionMode.RESUME, model=["blizzard:basic"])
    envelope = replace(base, node=replace(base.node, session_harnesses=["gone"]))

    _enter(ctx, envelope)

    assert default.spawns == [] and other.spawn_model_effort == []
    assert [e for e in store.open_escalations() if e.chunk_id == "ch_1"]


def test_a_head_whose_owner_has_no_transcript_source_is_still_resumed(tmp_path: Path):
    """An unresolvable *transcript source* is an unreadable signal, never a breach — distinct
    from the owner's own adapter being unresolvable, which does escalate. A rotate declaration
    leaves every check it cannot measure unmeasured, not forced every node entry."""
    store = _store(tmp_path)
    head = _seed_head(store, model="sonnet")
    with store.engine.begin() as conn:
        conn.execute(update(leases).where(leases.c.runner_id == FIXTURE_RUNNER_ID).values(harness_id="other"))

    default = FakeHarness(
        handle=WorkerHandle(session_id="default", pid=100, process_start_time="default", pgid=100), verdict="pass"
    )
    other = FakeHarness(
        handle=WorkerHandle(session_id="rotated", pid=200, process_start_time="other", pgid=200), verdict="pass"
    )
    other.resolved_model = "sonnet"
    registry = HarnessRegistry(
        {
            "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            # The owner's own adapter resolves fine; only its transcript source does not.
            "other": HarnessBinding(adapter=other, transcript_source=None),
        }
    )
    ctx = _ctx(store, FakeHub(), FakeProvider({"e1": "/ws/e1"}), default, minutes=1)
    ctx = replace(
        ctx,
        harnesses=registry,
        sessions=SessionResolver(
            leases=store,
            harnesses=registry,
            transcripts_wired=True,  # the lane is on
        ),
    )
    envelope = _bounded(SessionMode.RESUME, _rotate(max_context_tokens=1000), model=["blizzard:basic"])

    Spawner(ctx).enter_node("ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test")

    assert default.spawns == []
    assert other.resume_froms == [head]  # resumed — no rotation forced by the unmeasured check
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session == SessionReference("other", head)


@pytest.mark.parametrize("unavailable", [False, True], ids=["unknown-owner", "unavailable-owner"])
def test_a_pool_heads_unresolvable_owner_escalates_node_entry_in_place(tmp_path: Path, unavailable: bool):
    """An existing-session operation: the pool's head owner cannot be
    dispatched to, so the chunk escalates in place at node entry — never a blocked mint
    that loops forever, and never a substituted default harness."""
    store = _store(tmp_path)
    _seed_head(store, model="sonnet")
    with store.engine.begin() as conn:
        conn.execute(update(leases).where(leases.c.runner_id == FIXTURE_RUNNER_ID).values(harness_id="foreign"))
    store.record_closure(
        lease_id="lease_head", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW
    )

    default = FakeHarness(
        handle=WorkerHandle(session_id="default", pid=100, process_start_time="default", pgid=100), verdict="pass"
    )
    bindings = {
        CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
    }
    if unavailable:
        bindings["foreign"] = HarnessBinding(adapter=None, transcript_source=default.transcript_source())
    registry = HarnessRegistry(bindings)
    ctx = _ctx(store, FakeHub(), FakeProvider({"e1": "/ws/e1"}), default, minutes=1)
    ctx = replace(
        ctx,
        harnesses=registry,
        harness_selector=HarnessSelector(registry),
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
    )
    envelope = _bounded(SessionMode.RESUME, model=["blizzard:basic"])

    Spawner(ctx).enter_node("ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test")

    assert default.spawns == []  # never a substituted default harness
    assert store.active_lease_for_chunk("ch_1") is None  # escalated, not open
    escalations = [e for e in store.open_escalations() if e.chunk_id == "ch_1"]
    assert len(escalations) == 1

    events = [b for b in store.pending_outbound() if b.kind == EVENT_RECORDED and b.chunk_id == "ch_1"]
    assert len(events) == 1
    payload = json.loads(events[0].payload)
    assert payload["kind"] == "owner-unresolvable"
    assert payload["detail"] == {
        "via": "resume-owner",
        "harness_id": "foreign",
        "owner_status": "unavailable" if unavailable else "unknown",
    }

    escalation_events = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED and b.chunk_id == "ch_1"]
    assert len(escalation_events) == 1
    escalation_payload = json.loads(escalation_events[0].payload)
    assert escalation_payload["takeover_command"] == ""
    assert escalation_payload["wrapped_takeover_command"] == ""

    # Replay after a crash (or this same node simply re-entered) never double-escalates —
    # supersession (a later lease minted for the chunk) is the only way an escalation closes.
    Spawner(ctx).enter_node("ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test")
    assert default.spawns == []
    assert len([e for e in store.open_escalations() if e.chunk_id == "ch_1"]) == 1
    assert len([b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED and b.chunk_id == "ch_1"]) == 1


def test_the_escalation_mints_never_spawned_lease_costs_a_later_real_attempt_no_retry(tmp_path: Path):
    """The owner-unresolvable escalation mints a zero-budget, never-spawned lease at the SAME
    node a later real attempt resumes at. Once the owner is restored, that mint must not have
    spent any of the node's own retry budget — real attempts still get their full count."""
    store = _store(tmp_path)
    _seed_head(store, model="sonnet")
    with store.engine.begin() as conn:
        conn.execute(update(leases).where(leases.c.runner_id == FIXTURE_RUNNER_ID).values(harness_id="foreign"))
    store.record_closure(
        lease_id="lease_head", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    default = FakeHarness(
        handle=WorkerHandle(session_id="default", pid=100, process_start_time="default", pgid=100), verdict="pass"
    )
    registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source())}
    )
    hub = FakeHub()
    envelope = _bounded(SessionMode.RESUME, model=["blizzard:basic"])
    hub.envelopes["ch_1"] = envelope  # `Attempt.fail`'s own requeue re-reads it idempotently
    ctx = _ctx(store, hub, FakeProvider({"e1": "/ws/e1"}), default, minutes=1)
    ctx = replace(
        ctx,
        harnesses=registry,
        harness_selector=HarnessSelector(registry),
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
    )

    Spawner(ctx).enter_node(
        "ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test"
    )  # `foreign` unresolvable

    assert len([e for e in store.open_escalations() if e.chunk_id == "ch_1"]) == 1
    mint = store.latest_lease_for_chunk("ch_1")
    assert mint is not None and mint.node_id == "nd_verify" and mint.retries_max == 0
    # The zero-budget mint never spawned — excluded from `verify`'s own retry budget.
    assert store.attempt_count("ch_1", "nd_verify") == 0

    # The owner is restored and a real attempt resumes at that same node, so `attempt_count`
    # reads exactly one — were the never-spawned mint still counted, `fail` would escalate.
    now2 = _NOW + timedelta(minutes=5)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_real",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_verify",
                node_name="verify",
                epoch=mint.epoch + 1,
                retries_max=1,
                created_at=now2,
            )
        )
    )
    store.record_spawn(
        "lease_real",
        pid=5,
        process_start_time="t5",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-real"),
        spawned_at=now2,
    )
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=mint.epoch + 1,
    )
    real_lease = store.active_lease("lease_real")
    assert real_lease is not None
    assert store.attempt_count("ch_1", "nd_verify") == 1  # the mint still costs nothing

    # It fails — with its full budget available (`retried == 0 < retries_max == 1`), `fail`
    # retries rather than escalating a second time.
    Attempt(replace(ctx, clock=FixedClock(now2)), real_lease).fail(reason=LeaseClosureReason.FAILED, via="test")
    requeued = store.active_lease_for_chunk("ch_1")
    assert requeued is not None and requeued.lease_id != "lease_real"  # a genuine retry, not an escalation
    assert requeued.session == SessionReference(CLAUDE_CODE_HARNESS_ID, "default")  # the requeue's own fresh spawn


def test_a_head_with_no_model_stamp_cannot_drift(tmp_path: Path):
    """A pre-#144 lease reads NULL — *unknown*. Comparing an unknown against a resolved
    name would rotate every such session once, for no reason anyone could name."""
    store = _store(tmp_path)
    head = _seed_head(store, model=None)

    assert _resolve(store, _bounded(SessionMode.RESUME), resolved_model="opus") == head


def test_max_transcript_bytes_fires_against_the_real_repository_at_the_production_root(tmp_path: Path):
    """The threshold end to end over the **real** transcript source, at a
    production path shape — not a scripted size. Pins that the comparison actually reads
    the thing it thinks it is, since a silently-``None`` ``size_bytes`` would stay green."""
    store = _store(tmp_path)
    head = _seed_head(store)
    projects_root = tmp_path / "projects"
    project_dir = projects_root / ClaudeCodeTranscriptSource.mangle_cwd("/ws/e1")
    project_dir.mkdir(parents=True)
    (project_dir / f"{head}.jsonl").write_text("x" * 5000)
    source = ClaudeCodeTranscriptSource(str(projects_root), TranscriptErrorFactory(get_logger("test")))

    assert (
        _resolve(store, _bounded(SessionMode.RESUME, _rotate(max_transcript_bytes=10_000)), transcript_source=source)
        == head
    )
    assert (
        _resolve(store, _bounded(SessionMode.RESUME, _rotate(max_transcript_bytes=1_000)), transcript_source=source)
        is None
    )
