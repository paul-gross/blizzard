"""The reconciliation step functions — the loop logic (unit tier).

Each step is driven directly against a real tmp store with fakes at the seams
(``bzh:steppable-loop``): FILL claims and spawns, ADVANCE judges and buffers a
completion, PULL flushes and applies, a hub-node hold polls to release, REAP expires
an orphan or stalled worker, and the retry budget requeues then escalates."""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Sequence
from concurrent.futures import Executor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from structlog.testing import capture_logs

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.declaration_seeds import seed_git_commit_declaration
from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    SqlAlchemyRunnerStore,
    TieredFakeHarness,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
    make_stores,
    runner_store_errors,
    serving,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_local_pause_in_unit, record_requeue_in_unit, record_takeover_in_unit
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, EVENT_RECORDED, LEASE_MINTED, RUNNER_LOCALLY_PAUSED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.foundation.trace_ids import step_traceparent
from winter_fleet.runner.environments.provider import AcquiredEnvironment, WorktreeTarget
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.environments.worktree import IWorktreeGit
from winter_fleet.runner.harness.adapter import HarnessSpawnError, HarnessVersionChangedError, WorkerHandle
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability, HarnessVersionCache
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.health_cache import HARNESS_VERSION_REFRESH_SECONDS, HarnessHealthCache
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.preamble import (
    DEFAULT_BLIZZARD_PREAMBLE,
    PreambleFingerprint,
)
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.transcript import NullTranscriptSource
from winter_fleet.runner.hub.client import (
    ClaimRequest,
    HubClientError,
    QueueEntry,
    RouteClaimOutcome,
    SubscriptionDeclaration,
)
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.claim import InterruptedClaims
from winter_fleet.runner.lifecycle.judgement.judgement import Judgement
from winter_fleet.runner.lifecycle.judgement.produces import ProducesReconciler
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.lifecycle.session import HarnessSelection, HarnessSelector, SessionResolver, SkippedHarness
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.context import LoopConfig, ResolvedSubscription
from winter_fleet.runner.loop.steps import Advance, Fill, Pull, Reap, Resume
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.node_steps.chunk_state import ChunkSpend, ChunkState
from winter_fleet.runner.node_steps.envelope import ProducesSpec
from winter_fleet.runner.node_steps.submissions import ApplyReply, CompletionArtifact
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.schema import lease_closures, lease_spawns
from winter_fleet.runner.store.schema import metadata as runner_metadata

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_ALIVE = (100, "start-100")  # (pid, start_time) for a running worker
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _build_envelope(chunk: str = "ch_1"):
    return make_envelope(chunk, "build", node_id="nd_build", choices=_CHOICES)


def _seed_running_lease(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    lease: str = "lease_1",
    pid: int = 100,
    start: str = "start-100",
    session: str = "sess-a",
    epoch: int = 1,
):
    """A build lease already spawned into env e1, plus its binding."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=epoch,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=pid,
        process_start_time=start,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, session),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _chunk_with_cost(
    chunk_id: str = "ch_1",
    *,
    cost_usd: float,
    cost_partial: bool = False,
    estimated_cost_usd: float | None = None,
    status: ChunkStatus = ChunkStatus.RUNNING,
    route_runner_id: str | None = "r1",
    epoch: int = 1,
):
    """A hub-derived ``ChunkState`` carrying a scripted usage/cost total."""
    return ChunkState(
        chunk_id=chunk_id,
        status=status,
        latest_epoch=epoch,
        route_runner_id=route_runner_id,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        cost=ChunkSpend(
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=cost_usd,
            cost_partial=cost_partial,
            estimated_cost_usd=estimated_cost_usd,
        ),
    )


# FILL


def test_ambiguous_claim_waits_for_next_fill_to_rekey_before_advance_spawns(tmp_path: Path):
    class TimedOutClaimHub(FakeHub):
        def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
            self.claims.append(claim)
            self.chunks[claim.chunk_id] = ChunkState(
                chunk_id=claim.chunk_id,
                status=ChunkStatus.RUNNING,
                route_runner_id="r1",
                latest_epoch=1,
                route_workspace_id=claim.workspace_id,
                route_environment_ids=claim.environment_ids,
            )
            raise HubClientError("The read operation timed out")

    store = _store(tmp_path)
    hub = TimedOutClaimHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()
    Advance(ctx).run()
    assert store.held_environment_ids() == ["e1"]
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.route_token("ch_1") is None
    assert harness.spawns == []

    with capture_logs() as logs:
        Fill(ctx).run()
    assert hub.rekey_calls == ["ch_1"]
    assert store.route_token("ch_1") == "rtok_rekeyed"
    assert [entry["event"] for entry in logs].index("route token stashed") < [entry["event"] for entry in logs].index(
        "adopting interrupted claim — spawning current node"
    )
    assert store.active_lease_for_chunk("ch_1") is not None
    assert len(harness.spawns) == 1


def test_fill_claims_acquires_binds_and_spawns(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1
    assert hub.claims[0].environment_ids == ["e1"]
    assert len(harness.spawns) == 1
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.pid == 100 and lease.session_id == "sess-a"
    assert store.held_environment_ids() == ["e1"]
    # The spawn buffered a lease.minted fact for the flusher, naming the lease
    # and carrying its epoch — the fence input the hub consumes.
    buffered = store.pending_outbound()
    assert [b.kind for b in buffered] == [LEASE_MINTED]
    assert buffered[0].lease_id == lease.lease_id


@pytest.mark.parametrize(
    ("node_values", "node_nudges", "settings", "expected"),
    [
        ((None, None, None), None, None, (2, 600, None, 1)),
        ((None, None, None), None, (5, 45, 90, 3), (5, 45, 90, 3)),
        ((0, 12, 30), 0, (5, 45, 90, 3), (0, 12, 30, 0)),
    ],
)
def test_fill_freezes_node_values_then_runner_settings_then_builtins(
    tmp_path: Path,
    node_values: tuple[int | None, int | None, int | None],
    node_nudges: int | None,
    settings: tuple[int, int, int, int] | None,
    expected: tuple[int, int, int | None, int],
) -> None:
    node_retries, node_timeout, node_limit = node_values
    store = _store(tmp_path)
    hub = FakeHub()
    env = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        retries_max=node_retries,
        checks=["lint"],
        checks_timeout=node_timeout,
        time_limit_seconds=node_limit,
        nudges=node_nudges,
    )
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    config = LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1)
    if settings:
        config = replace(config, node_defaults=RunnerNodeDefaults(*settings))
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
    )

    Fill(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert (lease.retries_max, lease.checks_timeout_seconds, lease.time_limit_seconds, lease.nudges) == expected


def test_existing_session_spawn_dispatches_to_exact_owner_and_preserves_it(tmp_path: Path):
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    owner = FakeHarness(
        handle=WorkerHandle(session_id="shared", pid=200, process_start_time="other-start", pgid=200), verdict="pass"
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=default,
        probe=FakeProbe(),
    )
    ctx = replace(
        ctx,
        harnesses=HarnessRegistry(
            {
                "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
                "other": HarnessBinding(adapter=owner, transcript_source=owner.transcript_source()),
            }
        ),
    )

    Spawner(ctx).spawn(
        "ch_1",
        _build_envelope(),
        [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")],
        via="test",
        resume_from=SessionReference("other", "shared"),
    )

    assert default.spawns == []
    assert owner.resume_froms == ["shared"]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session == SessionReference("other", "shared")
    assert store.session_preamble_fingerprint(SessionReference("other", "shared")) is not None
    assert store.session_preamble_fingerprint(SessionReference("claude_code", "shared")) is None


def test_unknown_existing_session_owner_blocks_before_lease_mint(tmp_path: Path):
    """An unresolvable recorded owner blocks this one spawn — logged, never raised, and
    never a fresh lease minted under a substituted harness — so the caller's own sweep
    (FILL's remaining slots, ADVANCE's held-chunk poll) still reaches every other chunk."""
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=default,
        probe=FakeProbe(),
    )

    Spawner(ctx).spawn(
        "ch_1",
        _build_envelope(),
        [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")],
        via="test",
        resume_from=SessionReference("missing", "shared"),
    )

    assert default.spawns == []
    assert store.active_lease_for_chunk("ch_1") is None


def test_requeue_mints_a_fresh_session_under_the_failed_sessions_exact_owner(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    with store.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE leases SET harness_id = 'other' WHERE lease_id = 'lease_1'")
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    other = FakeHarness(
        handle=WorkerHandle(session_id="other-fresh", pid=200, process_start_time="other-start", pgid=200),
        verdict="pass",
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    registry = HarnessRegistry(
        {
            "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "other": HarnessBinding(adapter=other, transcript_source=other.transcript_source()),
        }
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe())
    ctx = replace(
        ctx,
        harnesses=registry,
        sessions=SessionResolver(
            leases=store,
            harnesses=registry,
            transcripts_wired=True,
        ),
    )
    failed = store.active_lease("lease_1")
    assert failed is not None

    Attempt(ctx, failed).requeue()

    assert default.spawns == []
    assert other.resume_froms == [None]
    retried = store.lease_for_session(SessionReference("other", "other-fresh"))
    assert retried is not None and retried.session == SessionReference("other", "other-fresh")


def test_requeue_after_a_pre_spawn_failure_keeps_the_minted_owner(tmp_path: Path):
    """A mint under a non-default owner that fails before spawn records no session — its
    retry must still requeue under that same minted owner, never the default harness a
    session-keyed read would fall back to once ``session_id`` stays null."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_mint_owner("lease_1", "other")
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    other = FakeHarness(
        handle=WorkerHandle(session_id="other-fresh", pid=200, process_start_time="other-start", pgid=200),
        verdict="pass",
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    registry = HarnessRegistry(
        {
            "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "other": HarnessBinding(adapter=other, transcript_source=other.transcript_source()),
        }
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe())
    ctx = replace(
        ctx,
        harnesses=registry,
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
    )
    failed = store.active_lease("lease_1")
    assert failed is not None and failed.session is None  # minted, never spawned

    Attempt(ctx, failed).requeue()

    assert default.spawns == []
    assert other.resume_froms == [None]


# Harness selection


def test_harness_selection_prefers_declared_order_over_model_preference_order():
    """A later member resolving the more-preferred model still loses to an earlier member
    resolving a less-preferred one — declared order is the selection key, never which
    preference matched — and selection over the same envelope is deterministic."""
    h_early = TieredFakeHarness(
        tiers={"custom-b": "sonnet"}, handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1)
    )
    h_late = TieredFakeHarness(
        tiers={"custom-a": "opus"}, handle=WorkerHandle(session_id="s", pid=2, process_start_time="t", pgid=2)
    )
    registry = HarnessRegistry(
        {
            "h_early": HarnessBinding(adapter=h_early, transcript_source=h_early.transcript_source()),
            "h_late": HarnessBinding(adapter=h_late, transcript_source=h_late.transcript_source()),
        }
    )
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        session_harnesses=["h_early", "h_late"],
        session_model=["custom-a", "custom-b"],
    )
    selector = HarnessSelector(harnesses=registry)

    first = selector.select(envelope.node)
    second = selector.select(envelope.node)

    assert first == second == HarnessSelection(harness_id="h_early", skipped=())


def test_harness_selection_skips_unresolvable_and_untiered_members_in_order():
    h_no_tier = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    h_no_tier.resolved_model_strict = None
    h_ok = FakeHarness(handle=WorkerHandle(session_id="s", pid=2, process_start_time="t", pgid=2), verdict=None)
    h_ok.resolved_model_strict = "ok-model"
    registry = HarnessRegistry(
        {
            "h_unavail": HarnessBinding(),
            "h_no_tier": HarnessBinding(adapter=h_no_tier, transcript_source=h_no_tier.transcript_source()),
            "h_ok": HarnessBinding(adapter=h_ok, transcript_source=h_ok.transcript_source()),
        }
    )
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        session_harnesses=["h_missing", "h_unavail", "h_no_tier", "h_ok"],
        session_model=["some-pref"],
    )

    selection = HarnessSelector(harnesses=registry).select(envelope.node)

    assert selection == HarnessSelection(
        harness_id="h_ok",
        skipped=(
            SkippedHarness("h_missing", "unknown"),
            SkippedHarness("h_unavail", "unavailable"),
            SkippedHarness("h_no_tier", "no-authored-tier"),
        ),
    )


def test_harness_selection_skips_a_member_health_has_withdrawn():
    """A member health has marked unavailable is skipped with its own
    reason, distinct from ``"unavailable"``'s no-binding-at-all meaning — and the check
    reads the cache's last-computed result only, never triggering a probe mid-selection."""
    h_unhealthy = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    h_ok = FakeHarness(handle=WorkerHandle(session_id="s", pid=2, process_start_time="t", pgid=2), verdict=None)
    registry = HarnessRegistry(
        {
            "h_unhealthy": HarnessBinding(adapter=h_unhealthy, transcript_source=h_unhealthy.transcript_source()),
            "h_ok": HarnessBinding(adapter=h_ok, transcript_source=h_ok.transcript_source()),
        }
    )

    class _NeverBinaryProbe:
        def binary_present(self) -> bool:
            return False

        def config_conflicts(self) -> tuple[str, ...]:
            return ()

        def probe_authentication(self) -> bool:
            return True

        def supported_version(self) -> None:
            return None

        def supported_version_display(self) -> None:
            return None

        def normalize_version(self, raw: str | None) -> str | None:
            return raw

        def classifies_offline(self) -> bool:
            return False

        def declared_degradations(self) -> tuple[()]:
            return ()

    class _NoSelftestResults:
        def latest_selftest_result(self, harness_id: str):
            del harness_id
            return None

    health = HarnessHealthCache(
        corpus=CommittedCorpus(),
        clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
        probes={"h_unhealthy": _NeverBinaryProbe()},
        selftest_results=_NoSelftestResults(),
    )
    health.refresh("h_unhealthy", adapter=h_unhealthy, observed_version=None)
    envelope = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session_harnesses=["h_unhealthy", "h_ok"]
    )

    selection = HarnessSelector(harnesses=registry, health=health).select(envelope.node)

    assert selection == HarnessSelection(harness_id="h_ok", skipped=(SkippedHarness("h_unhealthy", "unhealthy"),))


def test_harness_selection_empty_model_preference_selects_first_available_member():
    h1 = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    h1.resolved_model_strict = None  # would fail strict resolution — irrelevant with no preference at all
    registry = HarnessRegistry({"h1": HarnessBinding(adapter=h1, transcript_source=h1.transcript_source())})
    envelope = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session_harnesses=["h_missing", "h1"]
    )

    selection = HarnessSelector(harnesses=registry).select(envelope.node)

    assert selection == HarnessSelection(harness_id="h1", skipped=(SkippedHarness("h_missing", "unknown"),))


def test_harness_selection_single_member_selects_regardless_of_model_resolvability(spawn_executor: Executor):
    """The single-member exception: with nothing else to select, the model check never
    runs at all, and `resolve_model`'s own left-to-right-then-adapter-default fallback is
    left to compute the stamp exactly as it does today."""
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary="claude",
        model="claude-opus-5",
        process=FakeProbe(),
        launcher=ProcessLauncher(FakeProbe(), executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )
    registry = HarnessRegistry({"h1": HarnessBinding(adapter=adapter, transcript_source=NullTranscriptSource())})
    envelope = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session_harnesses=["h1"], session_model=["gpt-5.3-codex"]
    )

    selection = HarnessSelector(harnesses=registry).select(envelope.node)

    assert selection == HarnessSelection(harness_id="h1", skipped=())
    assert adapter.resolve_model(envelope.node.session_model) == "claude-opus-5"


def test_harness_selection_single_member_with_an_authored_tier_it_cannot_map_is_skipped():
    """An authored tier is never a "maybe this wasn't meant for me" preference like a bare
    native name — a single acceptable harness that cannot resolve it must still be skipped,
    never fall back to its own ambient default (worker-spawn.md)."""
    h1 = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    h1.resolved_model_strict = None
    registry = HarnessRegistry({"h1": HarnessBinding(adapter=h1, transcript_source=h1.transcript_source())})
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        session_harnesses=["h1"],
        session_model=["blizzard:frontier"],
    )

    selection = HarnessSelector(harnesses=registry).select(envelope.node)

    assert selection == HarnessSelection(harness_id=None, skipped=(SkippedHarness("h1", "no-authored-tier"),))


def test_harness_selection_native_name_in_a_two_member_set_does_not_match_the_other_harness(
    spawn_executor: Executor,
):
    claude = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary="claude",
        model="claude-opus-5",
        process=FakeProbe(),
        launcher=ProcessLauncher(FakeProbe(), executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )
    foreign = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    foreign.resolved_model_strict = None  # "sonnet" means nothing to a harness that isn't claude_code
    registry = HarnessRegistry(
        {
            "foreign": HarnessBinding(adapter=foreign, transcript_source=foreign.transcript_source()),
            "claude_code": HarnessBinding(adapter=claude, transcript_source=NullTranscriptSource()),
        }
    )
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        session_harnesses=["foreign", "claude_code"],
        session_model=["sonnet"],
    )

    selection = HarnessSelector(harnesses=registry).select(envelope.node)

    assert selection == HarnessSelection(
        harness_id="claude_code", skipped=(SkippedHarness("foreign", "no-authored-tier"),)
    )


def test_fresh_mint_with_no_acceptable_set_mints_under_the_runner_default(tmp_path: Path):
    """Unchanged from today: an envelope authoring no ``session_harnesses`` never reaches
    the selector at all."""
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe()
    )

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )

    assert default.spawns != []
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.harness_id == CLAUDE_CODE_HARNESS_ID


@pytest.mark.parametrize("platform_tracing", [True, False])
def test_spawn_preamble_carries_the_step_traceparent_only_with_platform_tracing_on(
    tmp_path: Path, platform_tracing: bool
):
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    config = LoopConfig(
        runner_name="r1",
        runner_id=FIXTURE_RUNNER_ID,
        bindings=serving(),
        agents=1,
        platform_tracing=platform_tracing,
    )
    ctx = make_context(
        store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe(), config=config
    )

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    expected = step_traceparent("ch_1", lease.epoch) if platform_tracing else ""
    assert default.spawns[0][1].traceparent == expected
    assert Spawner(ctx).preamble(lease, []).traceparent == expected


def test_fresh_mint_with_no_acceptable_set_tracks_registry_order_not_a_hardcoded_id(tmp_path: Path):
    """The no-``session_harnesses`` fallback must agree with ``capability_snapshot``'s own
    default: a registry with a non-Claude-Code binding first spawns under
    that binding, never a hardcoded ``claude_code``."""
    store = _store(tmp_path)
    first = FakeHarness(
        handle=WorkerHandle(session_id="first-a", pid=300, process_start_time="first-start", pgid=300), verdict="pass"
    )
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    registry = HarnessRegistry(
        {
            "first": HarnessBinding(adapter=first, transcript_source=first.transcript_source()),
            CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
        }
    )
    ctx = make_context(
        store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe()
    )
    ctx = replace(
        ctx,
        harnesses=registry,
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
    )

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )

    assert first.spawns != []
    assert default.spawns == []
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.harness_id == "first"


def test_fresh_mint_selects_the_acceptable_harness_and_a_retry_stays_under_it(tmp_path: Path):
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict=None)
    chosen = FakeHarness(
        handle=WorkerHandle(session_id="chosen-a", pid=200, process_start_time="chosen-start", pgid=200), verdict=None
    )
    chosen.resolved_model = "chosen-model"
    registry = HarnessRegistry(
        {
            CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "chosen": HarnessBinding(adapter=chosen, transcript_source=chosen.transcript_source()),
        }
    )
    envelope = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES, session_harnesses=["chosen"])
    hub = FakeHub()
    hub.envelopes["ch_1"] = envelope
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe())
    ctx = replace(
        ctx,
        harnesses=registry,
        sessions=SessionResolver(leases=store, harnesses=registry, transcripts_wired=True),
        harness_selector=HarnessSelector(harnesses=registry),
    )

    Spawner(ctx).spawn("ch_1", envelope, [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test")

    assert default.spawns == []
    assert len(chosen.spawns) == 1
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.harness_id == "chosen" and lease.resolved_model == "chosen-model"

    # A within-node retry mints under the same selected harness — it never re-runs selection.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    Attempt(ctx, lease).fail(reason=LeaseClosureReason.REAPED, via="test")

    assert store.active_lease(lease.lease_id) is None  # closed by `fail`, then requeued
    retried = store.active_lease_for_chunk("ch_1")
    assert retried is not None and retried.lease_id != lease.lease_id and retried.harness_id == "chosen"
    assert len(chosen.spawns) == 2
    assert default.spawns == []


@pytest.mark.parametrize(
    ("harnesses", "head_model", "resumed"),
    [
        # An authored harness set over a tier resolves strictly: the strict mapping is what the head is held to.
        ([CLAUDE_CODE_HARNESS_ID], "strict-model", True),
        ([CLAUDE_CODE_HARNESS_ID], "loose-model", False),
        # With no authored set the same tier resolves leniently, never through the strict mapping.
        (None, "loose-model", True),
        (None, "strict-model", False),
    ],
)
def test_a_pool_heads_model_drift_is_judged_by_the_strictness_of_its_harness_set(
    tmp_path: Path, harnesses: list[str] | None, head_model: str, resumed: bool
):
    store = _store(tmp_path)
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
                resolved_model=head_model,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_head",
        pid=1,
        process_start_time="t",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-head"),
        spawned_at=_NOW,
    )
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    harness.resolved_model = "loose-model"
    harness.resolved_model_strict = "strict-model"
    ctx = make_context(
        store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe()
    )
    envelope = make_envelope(
        "ch_1",
        "verify",
        node_id="nd_verify",
        choices=_CHOICES,
        session=SessionMode.RESUME,
        session_source="code",
        session_name="code",
        session_model=["blizzard:basic"],
        session_harnesses=harnesses,
    )

    target = ctx.sessions.resolve_resume("ch_1", envelope.node, "/ws/e1")

    assert target.session == (SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-head") if resumed else None)


def test_requeue_escalates_when_the_failed_harness_falls_out_of_the_acceptable_set(tmp_path: Path):
    """The retry's missing guard is membership, not resolvability. `fail` always closes the
    failed lease before calling `requeue`, so `requeue` is driven directly here — its own
    membership check needs no closed lease to reach, unlike the still-open-lease guard `fail` uses."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_mint_owner("lease_1", "dropped")
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    default = FakeHarness(handle=_HANDLE, verdict=None)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session_harnesses=["other"]
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe())
    failed = store.active_lease("lease_1")
    assert failed is not None and failed.harness_id == "dropped"

    Attempt(ctx, failed).requeue()

    assert default.spawns == []
    # `requeue` never touches `lease_1` — only `fail` closes it in production. The membership
    # guard mints and closes its own owner-less lease to escalate on, never reopening this one.
    active = store.active_lease_for_chunk("ch_1")
    assert active is not None and active.lease_id == "lease_1"
    escalations = [e for e in store.open_escalations() if e.chunk_id == "ch_1"]
    assert len(escalations) == 1 and escalations[0].lease_id != "lease_1"
    events = [b for b in store.pending_outbound() if b.kind == EVENT_RECORDED and b.chunk_id == "ch_1"]
    assert len(events) == 1
    payload = json.loads(events[0].payload)
    assert payload["kind"] == "no-acceptable-harness"
    assert payload["detail"] == {
        "via": "requeue",
        "attempted": ["other"],
        "skipped": [{"harness_id": "dropped", "reason": "not-a-member"}],
    }


def test_fresh_mint_with_no_acceptable_harness_escalates_and_never_double_escalates(tmp_path: Path):
    store = _store(tmp_path)
    default = FakeHarness(handle=_HANDLE, verdict="pass")
    untiered = FakeHarness(handle=WorkerHandle(session_id="s", pid=2, process_start_time="t", pgid=2), verdict=None)
    untiered.resolved_model_strict = None
    registry = HarnessRegistry(
        {
            CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "untiered": HarnessBinding(adapter=untiered, transcript_source=untiered.transcript_source()),
        }
    )
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        session_harnesses=["missing", "untiered"],
        session_model=["some-pref"],
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = envelope
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=default, probe=FakeProbe())
    ctx = replace(ctx, harnesses=registry, harness_selector=HarnessSelector(harnesses=registry))

    Spawner(ctx).spawn("ch_1", envelope, [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test")

    assert default.spawns == [] and untiered.spawns == []
    assert store.active_lease_for_chunk("ch_1") is None
    escalations = [e for e in store.open_escalations() if e.chunk_id == "ch_1"]
    assert len(escalations) == 1
    events = [b for b in store.pending_outbound() if b.kind == EVENT_RECORDED and b.chunk_id == "ch_1"]
    assert len(events) == 1
    payload = json.loads(events[0].payload)
    assert payload["kind"] == "no-acceptable-harness"
    assert payload["detail"] == {
        "via": "test",
        "attempted": ["missing", "untiered"],
        "skipped": [
            {"harness_id": "missing", "reason": "unknown"},
            {"harness_id": "untiered", "reason": "no-authored-tier"},
        ],
    }
    recorded = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED and b.chunk_id == "ch_1"]
    assert len(recorded) == 1
    escalation = json.loads(recorded[0].payload)
    assert escalation["cause"] == "no-acceptable-harness"
    assert escalation["detail"] == (
        "attempted missing, untiered — missing: unknown, untiered: no-authored-tier (via test)"
    )

    # A second pass over the same chunk stacks no second escalation.
    Spawner(ctx).spawn("ch_1", envelope, [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test")
    assert len(store.open_escalations()) == 1


def test_new_spawn_generations_record_their_bindings_actual_harness_version(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.harness_version = "fresh-1.0"
    probe = FakeProbe(alive={(100, "start-100"), (201, "start-201")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=0)
    harness.harness_version = "resume-2.0"
    harness.resume_pid = 201

    Resume(ctx).run()

    with store.engine.connect() as conn:
        generations = conn.execute(
            select(lease_spawns.c.harness_id, lease_spawns.c.harness_version)
            .where(lease_spawns.c.runner_id == FIXTURE_RUNNER_ID)
            .order_by(lease_spawns.c.id)
        ).all()
    assert generations == [("claude_code", "fresh-1.0"), ("claude_code", "resume-2.0")]


@pytest.mark.parametrize(
    ("workspace_root", "environments", "expected_cwd"),
    [
        ("", [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], "/ws/e1"),
        ("", [], None),
        ("/ws", [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], "/ws"),
    ],
)
def test_a_fresh_spawn_freezes_its_spawn_cwd_on_the_new_transcript_segment(
    tmp_path: Path, workspace_root: str, environments: list[AcquiredEnvironment], expected_cwd: str | None
):
    """The segment carries the cwd the worker was spawned into: the workspace root when one is
    configured, else the first environment's workdir, else nothing."""
    store = _store(tmp_path)
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1",
            runner_id=FIXTURE_RUNNER_ID,
        ),
        spawn_root=workspace_root,
    )

    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    Spawner(ctx).spawn("ch_1", _build_envelope(), environments, via="test")

    segments = ctx.stores.transcript_ledger.transcript_segments_for_chunk("ch_1")
    assert len(segments) == 1
    assert segments[0].spawn_cwd == expected_cwd


def test_a_version_probe_that_comes_back_empty_still_spawns_and_records_no_version(tmp_path: Path):
    """``observe_version`` is read BEFORE the spawn and is bounded and non-raising at the
    adapter, so a lease still gets its pid recorded with no version at all, never an
    unrecorded worker or a blocked tick."""
    store = _store(tmp_path)
    hub = FakeHub()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.harness_version = None  # the adapter's own catch already reduced a hang/raise to this
    probe = FakeProbe(alive={(100, "start-100")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.pid == 100  # the spawn itself is entirely unaffected
    with store.engine.connect() as conn:
        (harness_id, version) = conn.execute(
            select(lease_spawns.c.harness_id, lease_spawns.c.harness_version).where(
                lease_spawns.c.runner_id == FIXTURE_RUNNER_ID
            )
        ).one()
    assert (harness_id, version) == ("claude_code", None)


def test_a_provisional_record_write_that_raises_kills_the_still_unconfirmed_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An ordinary exception (never an OS crash) does not disarm the deferred launch on
    its own — `Spawner.spawn` must kill the group itself rather than leave it parked forever
    with no durable record for REAP to ever find."""
    store = _store(tmp_path)
    probe = FakeProbe(alive={(100, "start-100")})
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
    )

    def _raise(
        lease_id: str,
        *,
        pid: int,
        process_start_time: str,
        pgid: int | None,
        spawned_at: datetime,
        harness_id: str,
        host_settings_revision: int | None = None,
        runner_settings_revision: int | None = None,
        transcripts_root: str | None = None,
    ) -> None:
        raise RuntimeError("durable write failed")

    monkeypatch.setattr(store, "record_provisional_spawn", _raise)

    with pytest.raises(RuntimeError, match="durable write failed"):
        Spawner(ctx).spawn(
            "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
        )

    assert probe.killed_groups == [_HANDLE.pgid]


def test_judgement_collection_checks_output_with_the_recorded_owner(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    with store.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE leases SET harness_id = 'other' WHERE lease_id = 'lease_1'")
    default = FakeHarness(handle=_HANDLE, verdict="pass", judge_output_usable=True)
    owner = FakeHarness(handle=_HANDLE, verdict="pass", judge_output_usable=False)
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=default,
        probe=FakeProbe(),
    )
    ctx = replace(
        ctx,
        harnesses=HarnessRegistry(
            {
                "claude_code": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
                "other": HarnessBinding(adapter=owner, transcript_source=owner.transcript_source()),
            }
        ),
    )
    output_path = ctx.elicitation_files.output_path("lease_1", 1, attempt=0)
    store.record_elicitation_launch("lease_1", 1, output_path=output_path, at=_NOW)
    Path(output_path).write_text("candidate output")
    elicitation = store.in_flight_elicitation("lease_1", 1)
    lease = store.active_lease("lease_1")
    assert elicitation is not None and lease is not None

    Judgement(ctx, lease, _build_envelope(), store.bindings_for_chunk("ch_1")).collect(elicitation)

    # The owner rejected the output, so collection relaunched through that same owner. The
    # default would have accepted it and must remain entirely untouched.
    assert len(owner.judged) == 1
    assert default.judged == []


def test_spawn_preamble_carries_lease_and_local_api(tmp_path: Path):
    """The worker preamble carries the runner-minted identity the heartbeat hook needs."""
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, local_api_url="http://127.0.0.1:9999"),
    )

    Fill(ctx).run()

    _, preamble = harness.spawns[0]
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    assert preamble.lease_id == lease.lease_id
    assert preamble.local_api_url == "http://127.0.0.1:9999"


def test_route_token_never_reaches_the_worker_preamble_or_prompt(tmp_path: Path):
    """Containment: the route token lives only in the runner store and
    stamped outbound payloads — never in ``WorkerPreamble``, so it can never reach the
    worker's environment or its rendered prompt."""
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env, route_token="super-secret-route-token")
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert store.route_token("ch_1") == "super-secret-route-token"  # stashed locally, as expected
    _, preamble = harness.spawns[0]
    for field_value in (
        preamble.lease_id,
        preamble.local_api_url,
        preamble.workspace_root,
        preamble.prompt_prefix,
        preamble.stdout_path,
    ):
        assert "super-secret-route-token" not in field_value
    assert not hasattr(preamble, "route_token")


def test_fill_reports_lease_mint_to_hub(tmp_path: Path):
    """Every node-step spawn reports its lease.minted so the hub's fence tracks it."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope())
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Fill(ctx).run()

    # The lease.minted rides the outbound buffer (store-and-forward); PULL's
    # flusher reports it up to POST /events, so it is not pushed inline at spawn.
    buffered = [b for b in store.pending_outbound() if b.kind == LEASE_MINTED]
    assert len(buffered) == 1
    assert json.loads(buffered[0].payload) == {
        "chunk_id": "ch_1",
        "epoch": 1,
        "lease_id": buffered[0].lease_id,
        "route_token": "rtok_test",
    }
    assert buffered[0].lease_id is not None
    Pull(ctx).run()
    assert [(f.kind, json.loads(f.payload_text)["epoch"]) for f in hub.pushed] == [(LEASE_MINTED, 1)]


def test_fill_stashes_the_claims_route_token(tmp_path: Path):
    """A won claim's plaintext route token is stashed locally, keyed by
    chunk — the read the store's own :meth:`route_token` serves back."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope(), route_token="rtok-abc123")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Fill(ctx).run()

    assert store.route_token("ch_1") == "rtok-abc123"


def test_fill_mints_a_lease_capability_token_and_carries_its_plaintext_to_spawn(tmp_path: Path):
    """A per-lease capability token is minted alongside the
    lease: its sha256 hash lands durably, and its plaintext rides only the spawn
    preamble — never the store — for ``BLIZZARD_LEASE_TOKEN`` to carry into the env."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope())
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    _, preamble = harness.spawns[0]
    assert preamble.lease_token
    assert store.lease_token_hash(lease.lease_id) == TokenHash(preamble.lease_token).hex


def test_completion_and_decision_submissions_carry_the_stashed_route_token(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope(), route_token="rtok-abc123")
    hub.envelopes["ch_1"] = _build_envelope()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Fill(ctx).run()  # claims and stashes the token, spawns the worker
    Advance(ctx).run()  # worker "exited" (FakeProbe reports it dead) — launches the elicitation
    Advance(ctx).run()  # collects it — judged and buffered

    buffered = [b for b in store.pending_outbound() if b.kind == "completion.submitted"]
    assert len(buffered) == 1
    submission = json.loads(buffered[0].payload)["submission"]
    assert submission["route_token"] == "rtok-abc123"


def test_same_runner_requeue_after_failure_reuses_the_same_route_token(tmp_path: Path):
    """A same-runner requeue re-spawns under the route already held — no fresh claim —
    so it must keep presenting the token that claim minted."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope(), route_token="rtok-abc123")
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(handle=_HANDLE, verdict=None)  # no parseable <Choice> -> fail -> requeue
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()  # claims (epoch 1), stashes the token
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — verdict-less exit -> fail attempt -> requeue in place (epoch 2)

    lease_mints = [json.loads(b.payload) for b in store.pending_outbound() if b.kind == LEASE_MINTED]
    assert [m["epoch"] for m in lease_mints] == [1, 2]
    assert all(m["route_token"] == "rtok-abc123" for m in lease_mints)  # same token both times


def test_fill_conflict_releases_and_does_not_bind(tmp_path: Path):
    from winter_fleet.runner.hub.client import ClaimConflict, RouteClaimOutcome

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = RouteClaimOutcome(conflict=ClaimConflict(chunk_id="ch_1", held_by_runner_id="r2"))
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert provider.released == ["e1"]  # released the acquired-but-unclaimed env
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []


def test_fill_paused_denial_releases_and_stops_filling(tmp_path: Path):
    """A 403 is distinct from a 409 conflict: the claim was refused outright,
    so FILL releases the binding and stops trying further slots this tick rather than
    keep racing claims that will be refused the same way."""
    from winter_fleet.runner.hub.client import PausedDenial, RouteClaimOutcome

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = RouteClaimOutcome(denied_paused=PausedDenial(chunk_id="ch_1", runner_id="r1"))
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1  # the claim was actually attempted
    assert provider.released == ["e1"]  # released the acquired-but-unclaimed env
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_terminal_denial_releases_and_keeps_filling(tmp_path: Path):
    """The must-fix-1 claim guard: the chunk was stopped between this
    runner's peek and its claim POST — not a fleet-wide brake, so FILL releases the
    binding and keeps trying its remaining slots, same as a race-loss conflict."""
    from winter_fleet.runner.hub.client import RouteClaimOutcome, TerminalDenial

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = RouteClaimOutcome(denied_terminal=TerminalDenial(chunk_id="ch_1", status="stopped"))
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1  # the claim was actually attempted
    assert provider.released == ["e1"]  # released the acquired-but-unclaimed env
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_dependency_denial_releases_and_keeps_filling(tmp_path: Path):
    """A distinct refusal: the chunk stands on a prerequisite that has
    not reached ``done`` — not a race loss, so FILL releases the binding and keeps
    trying its remaining slots, same as a terminal denial or a race-loss conflict."""
    from winter_fleet.runner.hub.client import DependencyDenial, RouteClaimOutcome

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = RouteClaimOutcome(
        denied_dependency=DependencyDenial(chunk_id="ch_1", prerequisite_chunk_id="ch_0")
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1  # the claim was actually attempted
    assert provider.released == ["e1"]  # released the acquired-but-unclaimed env
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_incompatible_denial_releases_and_keeps_filling(tmp_path: Path):
    """The runner's stored capabilities no longer cover the chunk — not a race loss or a
    dependency block, so FILL releases the binding, mints no lease, and keeps filling its
    remaining slots, as the terminal/dependency denials do."""
    from winter_fleet.runner.hub.client import IncompatibleDenial, RouteClaimOutcome

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = RouteClaimOutcome(
        denied_incompatible=IncompatibleDenial(chunk_id="ch_1", incompatible_runner_id="r1")
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1  # the claim was actually attempted
    assert provider.released == ["e1"]  # released the acquired-but-unclaimed env
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_strict_holds_at_a_dependency_denial_discovered_only_at_claim_time(tmp_path: Path):
    """review a dependency block discovered only at claim time — not reflected in the
    peeked snapshot's own ``blocked`` field, unlike ``test_fill_strict_holds_at_a_marked_head``'s
    statically-known one — must still hold strict mode at that head. With two open slots and
    a second, unmarked entry behind it, the whole run must stop at the first claim rather
    than falling through to attempt the second."""
    from winter_fleet.runner.hub.client import DependencyDenial, RouteClaimOutcome

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [
        QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0),
        QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=1),
    ]
    hub.claim_outcome = RouteClaimOutcome(
        denied_dependency=DependencyDenial(chunk_id="ch_1", prerequisite_chunk_id="ch_0")
    )
    provider = FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=2, queue_strict=True
        ),
    )

    Fill(ctx).run()

    assert [c.chunk_id for c in hub.claims] == ["ch_1"]  # ch_2 never attempted — held behind ch_1
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_reaches_past_a_marked_head_by_default(tmp_path: Path):
    """Reach-ahead, the default: a marked head is skipped for the first
    unmarked entry, at whatever depth in the peeked list."""
    from winter_fleet.runner.hub.client import QueueBlock

    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope("ch_2")
    hub.queue = [
        QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, blocked=QueueBlock(prerequisite_chunk_id="ch_0")),
        QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=1),
    ]
    hub.claim_outcome = claimed_outcome("ch_2", env)
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1
    assert hub.claims[0].chunk_id == "ch_2"
    assert len(harness.spawns) == 1


def test_fill_strict_holds_at_a_marked_head_and_idles(tmp_path: Path):
    """Strict (``[queue] strict``) yields no entry at a marked head rather
    than falling through to a later unmarked one — an idle tick, not a claim attempt."""
    from winter_fleet.runner.hub.client import QueueBlock

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [
        QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, blocked=QueueBlock(prerequisite_chunk_id="ch_0")),
        QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=1),
    ]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, queue_strict=True
        ),
    )

    Fill(ctx).run()

    assert hub.claims == []  # never attempted — held at the marked head
    assert store.list_active_leases() == []
    assert harness.spawns == []


@pytest.mark.parametrize("strict", [False, True])
def test_fill_finds_no_entry_when_every_peeked_chunk_is_marked(tmp_path: Path, strict: bool):
    """The whole-list scan's exhaustion boundary: every entry marked yields
    nothing under both the default reach-ahead and strict — pinned explicitly rather than
    left to converge with the strict case by accident."""
    from winter_fleet.runner.hub.client import QueueBlock

    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [
        QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, blocked=QueueBlock(prerequisite_chunk_id="ch_0")),
        QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=1, blocked=QueueBlock(prerequisite_chunk_id="ch_0")),
    ]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, queue_strict=strict
        ),
    )

    Fill(ctx).run()

    assert hub.claims == []
    assert store.list_active_leases() == []
    assert harness.spawns == []


def test_fill_env_bound_skips(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    provider = FakeProvider({}, refuse=True)
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Fill(ctx).run()

    assert hub.claims == []
    assert store.list_active_leases() == []


def test_fill_preparation_failure_skips_without_claiming(tmp_path: Path):
    """A reset-on-acquire step failure aborts the fill — no bind, no claim, no spawn."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    provider = FakeProvider({"e1": "/ws/e1"}, prepare_fail=True)
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Fill(ctx).run()

    assert hub.claims == []
    assert store.list_active_leases() == []
    assert store.held_environment_ids() == []


class _HeldIgnoringProvider(FakeProvider):
    """A provider that breaks its ``held_ids`` contract — hands out its whole pool every time."""

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        return super().acquire(chunk_id, count, [], targets)


def test_fill_refuses_a_held_environment_and_the_tick_still_advances(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An environment another chunk holds is refused at bind: no binding, no claim, only the
    environment no one else holds is given back, and the rest of the tick still runs."""
    import winter_fleet.runner.loop.tick as tick_module

    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_holder", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, environments_wanted=2)]
    provider = _HeldIgnoringProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    advanced: list[bool] = []

    class _RecordingAdvance(Advance):
        def run(self) -> None:
            advanced.append(True)
            super().run()

    monkeypatch.setattr(tick_module, "Advance", _RecordingAdvance)
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    tick(ctx)

    assert hub.claims == []
    assert store.list_active_leases() == []
    assert [(b.chunk_id, b.environment_id) for b in store.held_bindings()] == [("ch_holder", "e1")]
    assert provider.released == ["e2"]  # the holder keeps e1
    assert advanced == [True]


def test_fresh_fill_keeps_the_chunks_existing_binding(tmp_path: Path):
    """A ready queue entry cannot cause a fresh acquisition over its own held binding."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_holder", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.record_binding(chunk_id="ch_1", environment_id="e2", workdir="/ws/e2", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0, environments_wanted=2)]
    # A third environment keeps the pool looking free to the hint.
    provider = _HeldIgnoringProvider({"e1": "/ws/e1", "e2": "/ws/e2", "e3": "/ws/e3"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Fill(ctx).run()

    assert hub.claims == []
    assert {(b.chunk_id, b.environment_id) for b in store.held_bindings()} == {("ch_holder", "e1"), ("ch_1", "e2")}
    assert provider.released == []


def test_fill_respects_the_bindings_agents(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)  # one active lease already occupies the single slot
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=0)]
    provider = FakeProvider({"e2": "/ws/e2"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(alive={_ALIVE}),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1),
    )

    Fill(ctx).run()

    assert hub.claims == []  # no free slot


def test_fill_releases_a_binding_the_hub_reports_terminal_with_no_route(tmp_path: Path):
    """FILL's crash reconciler must not fall through silently on a held
    binding whose chunk the hub reports with no live route in a status that is neither
    ``ready`` nor ``running`` — an unmatched shape leaks the binding indefinitely."""
    store = _store(tmp_path)
    # A binding survives with no lease at all — the chunk's last lease already closed
    # (e.g. `transitioned`), the observed-in-production shape.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.DONE,
        latest_epoch=1,
        route_runner_id=None,  # no live route — terminal, hub-side
    )
    hub.queue = []  # nothing new to fill — the reconciler is the only path that could act
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Fill(ctx).run()

    assert store.held_environment_ids() == []
    assert store.live_tenure_chunk_ids() == []


def test_fill_peeks_once_per_claim_attempt_on_the_matched_path(tmp_path: Path):
    """A capability-asserting runner peeks fresh before every
    ``claim_one()`` attempt, since the single-entry response leaves no cache behind —
    each successive peek here advances past the chunk the previous attempt claimed."""
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue_responses = [
        [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)],
        [QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=0)],
    ]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    provider = FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=2),
    )

    Fill(ctx).run()

    assert hub.peek_queue_calls == 2  # one fresh peek per claim attempt, not one for the fill
    assert [c.harness_id for c in hub.peek_queue_requests[0].capabilities] == ["claude_code"]
    assert len(hub.claims) == 2  # both slots still filled, each off its own peek
    assert len(harness.spawns) == 2
    assert store.active_lease_for_chunk("ch_1") is not None
    assert store.active_lease_for_chunk("ch_2") is not None
    assert set(store.held_environment_ids()) == {"e1", "e2"}


def test_fill_peeks_with_this_runners_own_capability_snapshot_and_queue_strict_policy(tmp_path: Path):
    """The matched peek's request carries the same capability snapshot the registration
    push does (``capability_snapshot``), translating ``queue_strict`` into the wire
    policy: ``True`` -> ``"hold"``, ``False`` -> ``"pass-over"``."""
    store = _store(tmp_path)
    hub = FakeHub()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.harness_version = "1.2.3"
    harness.tier_ids = ("blizzard:frontier",)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, queue_strict=True),
    )

    Fill(ctx).run()

    assert len(hub.peek_queue_requests) == 1
    request = hub.peek_queue_requests[0]
    assert request.policy is QueueMatchPolicy.HOLD
    assert [c.harness_id for c in request.capabilities] == ["claude_code"]
    assert request.capabilities[0].default is True
    assert request.capabilities[0].version == "1.2.3"
    assert request.capabilities[0].tiers == ["blizzard:frontier"]


def test_fill_peeks_pass_over_by_default(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID),
    )

    Fill(ctx).run()

    assert hub.peek_queue_requests[0].policy is QueueMatchPolicy.PASS_OVER


# ADVANCE — exited worker (buffer) + PULL flush (deliver)


def test_advance_buffers_completion_then_flush_enters_hub_node(tmp_path: Path):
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
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    wt = FakeWorktreeGit()
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe(), worktree_git=wt)

    Advance(ctx).run()  # probe reports the worker dead (empty alive set) -> launches
    Advance(ctx).run()  # collects it -> exit-is-done

    # The declared commit was verified read-only and the completion is BUFFERED — not
    # yet submitted. Verified TWICE: once in the launch pass, ahead of the
    # produces-reconcile check, and again in the collect pass, ahead of the completion it
    # buffers — the two passes may be separated by a restart, so nothing durable carries
    # the launch pass's in-memory verdict forward; re-reading is the same idempotent
    # re-derivation `blizzard-context:/architecture/crash-correctness/runner.md`'s "Git-commit
    # verify" entry already rests on, freshened right before the artifact it gates is trusted.
    assert wt.verified_calls == [
        ("file:///origins/toy-api.git", "e1", "abc123"),
        ("file:///origins/toy-api.git", "e1", "abc123"),
    ]
    assert hub.completions == []
    buffered = [b for b in store.pending_outbound() if b.kind == "completion.submitted"]
    assert len(buffered) == 1 and buffered[0].lease_id == "lease_1"
    assert store.active_lease_for_chunk("ch_1") is not None  # still open, awaiting flush

    Pull(ctx).run()  # the flusher delivers the completion and drives the apply-response

    assert len(hub.completions) == 1
    chunk_id, submission = hub.completions[0]
    assert chunk_id == "ch_1"
    assert submission.choice == "pass"
    assert submission.epoch == 1
    assert submission.artifacts[0].commit_hash == "abc123"
    assert submission.artifacts[0].forge == "file:///origins/toy-api.git"
    assert store.active_lease_for_chunk("ch_1") is None  # build lease closed on flush
    assert store.held_environment_ids() == ["e1"]  # envs held for the hub node
    assert provider.released == []


def test_advance_reports_and_drops_a_declaration_whose_verify_is_false(tmp_path: Path):
    """A declared git commit whose read-only ``verify`` returns ``False`` is treated as
    *not covered*: the completion carries **no** ``git_commit`` artifact (Phase-2
    nudge), and is also reported, since silent non-coverage would let a chunk land done."""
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
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    wt = FakeWorktreeGit(False)  # every declaration fails verification
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe(), worktree_git=wt)

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    # verify WAS called on the declaration, but the False verdict dropped it, so the
    # buffered completion names no git-commit artifact. Verified twice — see the
    # re-verification note on `test_advance_buffers_completion_...`: once in the
    # launch pass, once in the collect pass.
    assert wt.verified_calls == [
        ("file:///origins/toy-api.git", "e1", "abc123"),
        ("file:///origins/toy-api.git", "e1", "abc123"),
    ]

    Pull(ctx).run()

    assert len(hub.completions) == 1
    _chunk_id, submission = hub.completions[0]
    assert submission.artifacts == []  # unverified -> dropped -> uncovered


def test_advance_drives_only_the_declared_branch_never_head_inference(tmp_path: Path):
    """ADVANCE drives ``verify(forge, branch, commit)`` only against the worker's own
    DECLARED branch, never the worktree's ambient HEAD. Pinned structurally
    too: no fake here carries a ``push``/``_current_branch`` method to infer from."""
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
        branch="feature/worker-declared",
        commit="deadbeef",
        declared_at=_NOW,
    )
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    wt = FakeWorktreeGit()
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe(), worktree_git=wt)

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    # Only the read-only verify ran, over the worker's own declared branch — no branch
    # was ever inferred off any local HEAD, detached or otherwise. Verified twice —
    # see the re-verification note on `test_advance_buffers_completion_...`.
    assert wt.verified_calls == [
        ("file:///origins/toy-api.git", "feature/worker-declared", "deadbeef"),
        ("file:///origins/toy-api.git", "feature/worker-declared", "deadbeef"),
    ]

    Pull(ctx).run()

    _chunk_id, submission = hub.completions[0]
    assert submission.artifacts[0].branch_name == "feature/worker-declared"

    # Structural guard: neither the Protocol nor the injected fake carries the machinery.
    for missing_attr in ("push", "find_produced_artifacts", "_current_branch"):
        assert not hasattr(IWorktreeGit, missing_attr)
        assert not hasattr(wt, missing_attr)
        with pytest.raises(AttributeError):
            getattr(wt, missing_attr)


def test_advance_elicits_verdict_exactly_once_while_flush_pending(tmp_path: Path):
    """A second ADVANCE before the flush must not re-elicit the buffered completion."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — judged and buffered
    Advance(ctx).run()  # completion already buffered -> the lease is skipped

    assert len(harness.judged) == 1  # judged once
    buffered = [b for b in store.pending_outbound() if b.kind == "completion.submitted"]
    assert len(buffered) == 1


def test_flush_next_spawns_next_node_in_place(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review" and lease.epoch == 2  # fresh epoch, same env
    assert store.held_environment_ids() == ["e1"]
    # The review node-step's fresh epoch is buffered for the flusher to report up so the
    # hub's fence advances — it rides the store-and-forward buffer, not an inline push.
    review_mints = [
        b for b in store.pending_outbound() if b.kind == LEASE_MINTED and json.loads(b.payload)["epoch"] == 2
    ]
    assert len(review_mints) == 1


def test_node_transition_removes_the_prior_leases_scratch_directory_and_creates_a_fresh_one(
    tmp_path: Path,
):
    """`Attempt.close`'s removal, reached through the ordinary `transitioned` closure a node
    entry drives: the entered lease keeps the claim and route, but gets its own directory."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    scratch = WorkerScratchDirs(str(tmp_path / "worker-tmp"))
    scratch.ensure("lease_1")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worker_scratch=scratch,
    )

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it
    Pull(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review" and lease.epoch == 2
    assert not os.path.exists(scratch.path("lease_1"))  # the prior epoch's own lease closed `transitioned`
    assert os.path.isdir(scratch.path(lease.lease_id))  # the entered node-step's lease got its own


def test_resumed_preamble_reuses_the_same_scratch_directory_a_fresh_spawn_got(tmp_path: Path):
    """`Spawner.preamble` (the resume/judge path) and `Spawner._worker_preamble` (fresh spawn)
    derive the same directory from the lease id alone — stable across a resumed invocation,
    which inherits none of the original spawn env."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    scratch = WorkerScratchDirs(str(tmp_path / "worker-tmp"))
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worker_scratch=scratch,
    )

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    fresh_tmpdir = harness.spawns[-1][1].tmpdir
    assert fresh_tmpdir == scratch.path(lease.lease_id)

    resumed = Spawner(ctx).preamble(lease, store.bindings_for_chunk("ch_1"))

    assert resumed.tmpdir == fresh_tmpdir


@pytest.mark.parametrize(
    ("choice", "assessment", "reason"),
    [
        ("fail", "BLOCKING: guard the empty input", "BLOCKING: guard the empty input"),
        ("pass", "  " + "🍦" * 1999 + " " + "more  ", "🍦" * 1999 + " "),
        ("pass", " \n ", None),
        ("pass", "", None),
    ],
    ids=["failure", "boundary", "blank", "empty"],
)
def test_advance_review_harvests_findings_asset_from_assessment(
    tmp_path: Path, choice: str, assessment: str, reason: str | None
):
    """A node that `produces` a name no git commit covers emits the assessment as an asset."""
    from tests.support.runner_fakes import make_envelope
    from winter_fleet.foundation.artifacts import ArtifactKind

    store = _store(tmp_path)
    # Seed a review lease (produces review-findings) already spawned into e1.
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_r",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_review",
                node_name="review",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_r",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=_build_envelope())]
    # Review is read-only: no git commit produced, but the judgement carries findings.
    harness = FakeHarness(handle=_HANDLE, verdict=choice, assessment=assessment)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
    )

    # `review-findings` is never attached, so the first exit resumes rather than judges;
    # the second, past the one-resume cap, falls through to judgement —
    # launching the detached elicitation; the third collects it.
    Advance(ctx).run()
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()  # the flusher delivers it to the hub (store-and-forward)

    _, submission = hub.completions[0]
    assert submission.choice == choice
    assert submission.reason == reason
    findings = [a for a in submission.artifacts if a.name == "review-findings"]
    assert len(findings) == 1
    assert findings[0].kind is ArtifactKind.ASSET
    assert findings[0].content == assessment
    assert findings[0].attached is False


def test_advance_review_node_drives_no_git_commit_verify_or_artifact(tmp_path: Path):
    """A node whose `produces:` is `[review-findings]` drives **no** git-commit
    declaration or verify at all — ``verify`` is never invoked and no ``GIT_COMMIT``
    artifact is produced, while findings still ride the asset path."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_r",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_review",
                node_name="review",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_r",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    # No `record_git_commit_declaration` call — a review-only worker declares nothing.

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=_build_envelope())]
    harness = FakeHarness(handle=_HANDLE, verdict="fail", assessment="BLOCKING: guard the empty input")
    wt = FakeWorktreeGit()
    ctx = make_context(
        store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe(), worktree_git=wt
    )

    # `review-findings` is never attached, so the first exit is resumed rather than
    # judged; the second, past the one-resume cap, falls through to judgement —
    # launching the detached elicitation; the third collects it.
    Advance(ctx).run()
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()

    assert wt.verified_calls == []  # no declaration for this lease -> verify never called
    _chunk_id, submission = hub.completions[0]
    assert [a.kind for a in submission.artifacts] == [ArtifactKind.ASSET]  # no GIT_COMMIT artifact
    assert submission.artifacts[0].name == "review-findings"


def test_collect_asset_artifacts_prefers_an_attachment_over_the_assessment():
    """A `produces` name with a durable attachment wins over the assessment."""
    envelope = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"])

    submitted = ProducesReconciler(envelope).collect_assets(
        [], "the assessment", {"review-findings": "attached content"}
    )

    assert len(submitted) == 1
    assert submitted[0].name == "review-findings"
    assert submitted[0].kind is ArtifactKind.ASSET
    assert submitted[0].content == "attached content"
    assert submitted[0].attached is True


def test_collect_asset_artifacts_falls_back_to_the_assessment_when_unattached():
    """A `produces` name with no attachment still emits the assessment, unattached."""
    envelope = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"])

    submitted = ProducesReconciler(envelope).collect_assets([], "the assessment", {})

    assert len(submitted) == 1
    assert submitted[0].content == "the assessment"
    assert submitted[0].attached is False


def test_collect_asset_artifacts_multi_asset_node_does_not_alias_attached_and_unattached_names():
    """The #90 aliasing bug: two `produces` names, only one attached, must now differ."""
    envelope = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings", "review-diary"]
    )

    submitted = ProducesReconciler(envelope).collect_assets(
        [], "the shared assessment", {"review-findings": "the real findings"}
    )

    by_name = {a.name: a for a in submitted}
    assert by_name["review-findings"].content == "the real findings"
    assert by_name["review-findings"].attached is True
    assert by_name["review-diary"].content == "the shared assessment"
    assert by_name["review-diary"].attached is False
    # The exact bug: the two names aliasing to the same assessment string.
    assert by_name["review-findings"].content != by_name["review-diary"].content


def test_collect_asset_artifacts_git_commit_precedence_over_an_attachment():
    """A name already covered by a git-commit artifact is never re-emitted as an asset,
    even when an attachment exists for that same name."""
    envelope = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES, produces=["toy-api"])
    git_artifacts = [
        CompletionArtifact(
            name="toy-api", kind=ArtifactKind.GIT_COMMIT, repo="toy-api", branch_name="b", commit_hash="deadbeef"
        )
    ]

    submitted = ProducesReconciler(envelope).collect_assets(
        git_artifacts, "assessment", {"toy-api": "should be ignored"}
    )

    assert submitted == []


def test_collect_asset_artifacts_git_commit_spec_never_yields_a_phantom_asset():
    """A `git_commit`-kind `produces` spec is skipped by kind, not name — even when no
    git-commit artifact actually covers it (a build node whose worker declared nothing
    yet), so its name is never aliased to the judgement assessment as a phantom ASSET."""
    envelope = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        produces=[ProducesSpec(name="commit", kind=ArtifactKind.GIT_COMMIT)],
    )

    submitted = ProducesReconciler(envelope).collect_assets([], "assessment", {})

    assert submitted == []


def test_flush_done_releases_environments(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []


def test_advance_skips_running_worker(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(alive={_ALIVE}),
    )

    Advance(ctx).run()  # worker alive -> nothing judged, nothing polled

    assert [b.kind for b in store.pending_outbound()] == ["lease.minted"]
    assert store.active_lease_for_chunk("ch_1") is not None


# Store-and-forward across an outage


def test_completion_survives_hub_outage_and_applies_once(tmp_path: Path):
    """Hub down mid-work -> completion buffered -> hub back -> flush applies exactly once."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Advance(ctx).run()  # worker exited -> launches the detached elicitation
    Advance(ctx).run()  # collects it -> completion buffered

    hub.down = True
    Pull(ctx).run()  # flush fails — the completion stays buffered
    assert hub.completions == []
    assert [b.kind for b in store.pending_outbound()] == ["lease.minted", "completion.submitted"]
    assert store.active_lease_for_chunk("ch_1") is not None  # not advanced

    hub.down = False
    Pull(ctx).run()  # hub back -> flush applies
    Pull(ctx).run()  # a redundant extra drain must not resubmit (buffer already acked)

    assert len(hub.completions) == 1  # applied exactly once
    assert store.pending_outbound() == []
    assert store.active_lease_for_chunk("ch_1") is None


# ADVANCE — hub-node poll


@pytest.mark.parametrize(
    ("restart_epoch", "hub_epoch", "prior_epoch", "adopts"),
    [(2, 4, 2, False), (4, 4, 2, True), (2, 2, 2, True), (2, 2, 5, False)],
    ids=["historical", "newer-current", "level-current", "stale-current"],
)
def test_fill_only_adopts_the_current_restart_epoch(
    tmp_path: Path, restart_epoch: int, hub_epoch: int, prior_epoch: int, adopts: bool
):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_prior",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=prior_epoch,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_prior",
        pid=100,
        process_start_time="old",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-prior"),
        spawned_at=_NOW,
    )
    store.record_closure(
        lease_id="lease_prior", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW
    )
    store.set_route_token("ch_1", token="tok", at=_NOW)
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        latest_epoch=hub_epoch,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        restart_epochs=[restart_epoch],
    )
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "retro", node_id="nd_retro", choices=_CHOICES, session=SessionMode.RESUME, epoch=hub_epoch
    )
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()
    if not adopts:
        assert harness.spawns == []
        if hub_epoch < prior_epoch:
            Advance(ctx).run()
            assert store.active_lease_for_chunk("ch_1") is None
            return
        Advance(ctx).run()
        lease = store.active_lease_for_chunk("ch_1")
        assert lease is not None and lease.session_id == "sess-prior"
        assert store.boundary(lease.lease_id, 1, "resume") is not None
    else:
        lease = store.active_lease_for_chunk("ch_1")
        assert lease is not None and lease.session_id == "sess-a"
        assert store.boundary(lease.lease_id, 1, "spawn") is not None


def _restarted_holding_unleased_claim(tmp_path: Path):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch_1", token="tok", at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        latest_epoch=1,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES, epoch=1)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    return store, harness, ctx


def test_restart_adopt_holds_while_a_takeover_is_open(tmp_path: Path):
    store, harness, ctx = _restarted_holding_unleased_claim(tmp_path)

    with capture_logs() as logs:
        Fill(ctx).run()

    assert harness.spawns == []
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.held_environment_ids() == ["e1"]  # the binding is kept
    held = [entry for entry in logs if entry["event"].startswith("holding interrupted claim")]
    assert [(e["log_level"], e["chunk_id"], e["takeover_id"]) for e in held] == [("debug", "ch_1", "tko_1")]


def test_restart_adopt_proceeds_once_the_takeover_closes(tmp_path: Path):
    store, harness, ctx = _restarted_holding_unleased_claim(tmp_path)
    store.record_takeover_end(takeover_id="tko_1", ended_at=_NOW)

    Fill(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "build"
    assert len(harness.spawns) == 1


def test_adopting_an_unleased_claim_passes_the_hubs_epoch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        latest_epoch=7,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES, epoch=7)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )
    epochs: list[int | None] = []
    original = InterruptedClaims.adopt

    def traced_adopt(self: InterruptedClaims, chunk_id: str, view: ChunkState, bindings: list[EnvBinding]) -> None:
        epochs.append(view.latest_epoch)
        return original(self, chunk_id, view, bindings)

    monkeypatch.setattr(InterruptedClaims, "adopt", traced_adopt)
    Fill(ctx).run()
    lease = store.active_lease_for_chunk("ch_1")
    assert epochs == [7]
    assert lease is not None and lease.node_name == "build"
    assert store.boundary(lease.lease_id, 1, "spawn") is not None


@pytest.mark.parametrize("token_held", [True, False], ids=["envelope-read", "token-rekey"])
def test_adopting_a_claim_the_hub_reports_ended_releases_it_and_stops_retrying(tmp_path: Path, token_held: bool):
    """An ended chunk is terminal like an unknown one: the binding is released and the next
    tick has nothing left to retry, rather than the generic hub-error retry."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    if token_held:
        store.set_route_token("ch_1", token="tok", at=_NOW)
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        latest_epoch=1,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )
    hub.ended.add("ch_1")
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    with capture_logs() as logs:
        Fill(ctx).run()
    assert [entry for entry in logs if entry["log_level"] == "error"] == []
    assert store.held_environment_ids() == []
    assert harness.spawns == []
    envelope_reads = list(hub.get_envelope_calls)
    Fill(ctx).run()
    assert hub.get_envelope_calls == envelope_reads


def test_poll_hub_node_releases_on_done(tmp_path: Path):
    store = _store(tmp_path)
    # A chunk held at a hub node: a binding but no active lease.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.DONE,
        latest_epoch=1,
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []


def test_poll_hub_node_releases_on_stopped(tmp_path: Path):
    store = _store(tmp_path)
    # A chunk stopped while parked at a hub node: a binding but no active lease.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.STOPPED,
        latest_epoch=1,
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []
    Advance(ctx).run()  # a further tick has nothing left to poll
    assert hub.hub_advance_calls == []


def test_poll_hub_node_waits_while_delivering(tmp_path: Path):
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.DELIVERING,
        latest_epoch=1,
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict="pass"), probe=FakeProbe()
    )

    Advance(ctx).run()

    assert provider.released == []  # still delivering — hold
    assert store.held_environment_ids() == ["e1"]
    # #66 re-drive path: a chunk parked at a hub node is polled via hub-advance every
    # tick — the mechanism that closes the deferred/pending-node liveness gap.
    assert hub.hub_advance_calls == ["ch_1"]


def test_advance_held_chunk_spawns_into_post_merge_node(tmp_path: Path):
    """#63: an authored ``merged -> <node>`` edge lands the chunk into a post-merge
    runner node while the coordinator retains the route. ADVANCE discovers the fresh
    transition and spawns into the already-held, warm environment."""
    store = _store(tmp_path)
    # A chunk held at the (former) deliver hub node: its prior build lease is closed, the
    # binding retained; the coordinator advanced it into ``verify`` at a HIGHER hub_epoch.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_build",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_closure(
        lease_id="lease_build", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW
    )
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=2,  # the coordinator's hub_epoch — ahead of the runner's minted epoch 1
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "verify", node_id="nd_verify", choices=_CHOICES)
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Advance(ctx).run()

    assert len(harness.spawns) == 1
    spawned_envelope, _ = harness.spawns[0]
    assert spawned_envelope.node.node_name == "verify"
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "verify"
    assert provider.released == []  # merged but running — still held, no release
    assert store.held_environment_ids() == ["e1"]


def test_advance_held_chunk_does_not_respawn_a_buffered_escalation(tmp_path: Path):
    """The epoch gate: a locally-escalated chunk whose fact is still buffered is NOT
    re-spawned. Until the buffered escalation flushes, the hub still derives ``running``
    at the SAME epoch — only a strictly-higher hub epoch is a genuine advance."""
    store = _store(tmp_path)
    # The runner minted a build lease at epoch 2, it failed retries-exhausted, the lease is
    # closed and the escalation buffered (not asserted here). The binding is retained.
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_esc",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=2,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_closure(lease_id="lease_esc", chunk_id="ch_1", node_id="nd_build", reason="failed", closed_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    # The hub has NOT advanced: it still reads running at the SAME epoch the runner minted (2),
    # because the escalation.recorded fact has not flushed yet.
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=2,
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())

    Advance(ctx).run()

    assert harness.spawns == []  # no re-spawn — the epoch gate held
    assert store.active_lease_for_chunk("ch_1") is None  # nothing minted
    assert store.held_environment_ids() == ["e1"]  # binding retained for the flush → needs_human


def test_advance_held_chunk_with_no_binding_and_no_active_lease_is_a_noop(tmp_path: Path):
    """A chunk with no binding at all never reaches ``_advance_held_chunk`` — it isn't
    in ``live_tenure_chunk_ids()`` — so a bare ADVANCE tick over an empty store spawns
    nothing (the degenerate case the new branch must not misfire on)."""
    store = _store(tmp_path)
    hub = FakeHub()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    Advance(ctx).run()

    assert store.held_environment_ids() == []


# Failure, requeue, escalation


def test_verdict_less_exit_fails_and_requeues(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=201, process_start_time="start-201", pgid=201), verdict=None
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — no parseable <Choice> -> failure -> requeue in place

    assert hub.completions == []  # never submitted a completion
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.epoch == 2  # a fresh attempt was spawned
    assert store.attempt_count("ch_1", "nd_build") == 2


def test_reap_orphan_requeues(tmp_path: Path):
    store = _store(tmp_path)
    # A lease minted but never spawned (pid None) with its binding already recorded.
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=1,
    )
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Reap(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.lease_id != "lease_1"  # a fresh lease replaced the orphan
    assert lease.pid == 202


def test_reap_orphan_requeue_removes_the_failed_leases_scratch_directory_and_creates_a_fresh_one(
    tmp_path: Path,
):
    """`Attempt.close`'s removal, reached through REAP's own orphan-requeue path: the closed
    lease's scratch directory is gone, and the fresh lease `requeue` spawns gets its own."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        latest_epoch=1,
    )
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    scratch = WorkerScratchDirs(str(tmp_path / "worker-tmp"))
    scratch.ensure("lease_1")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worker_scratch=scratch,
    )

    Reap(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.lease_id != "lease_1"
    assert not os.path.exists(scratch.path("lease_1"))  # the closed, orphaned lease's directory is gone
    assert os.path.isdir(scratch.path(lease.lease_id))  # the requeued fresh lease got its own


class _CountingHealthProbe:
    """A healthy probe counting the evaluations it was asked for."""

    def __init__(self) -> None:
        self.calls = 0

    def binary_present(self) -> bool:
        self.calls += 1
        return True

    def probe_authentication(self) -> bool:
        return True

    def config_conflicts(self) -> tuple[str, ...]:
        return ()

    def supported_version(self) -> None:
        return None

    def supported_version_display(self) -> None:
        return None

    def normalize_version(self, raw: str | None) -> str | None:
        return raw

    def classifies_offline(self) -> bool:
        return False

    def declared_degradations(self) -> tuple[()]:
        return ()


class _ResolvesAll:
    def resolve_model_strict(self, preferences: object) -> str | None:
        return "native"


class _VersionChangedHarness(FakeHarness):
    """Refuses its first ``refusals`` launches for a changed version, then launches as the fake does."""

    def __init__(self, *args: Any, refusals: int, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.refusals = refusals

    def spawn(self, *args: Any, **kwargs: Any) -> Any:
        if self.refusals > 0:
            self.refusals -= 1
            raise HarnessVersionChangedError("the service now reports version 2.2.0, not 2.1.4")
        return super().spawn(*args, **kwargs)


def _version_change_rig(tmp_path: Path, *, refusals: int):
    store = _store(tmp_path)
    clock = FixedClock(datetime(2026, 11, 5, 12, 0, 0, tzinfo=UTC))
    versions = HarnessVersionCache(clock=clock)
    assert versions.get(CLAUDE_CODE_HARNESS_ID, lambda: "2.1.4") == "2.1.4"
    probe = _CountingHealthProbe()
    health = HarnessHealthCache(
        clock=clock, probes={CLAUDE_CODE_HARNESS_ID: probe}, corpus=CommittedCorpus(), selftest_results=None
    )
    health.refresh(CLAUDE_CODE_HARNESS_ID, adapter=_ResolvesAll(), observed_version="2.1.4")
    harness = _VersionChangedHarness(handle=_HANDLE, verdict="pass", refusals=refusals)
    harness.harness_version = "2.2.0"
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        clock=clock,
        harness_versions=versions,
        harness_health=health,
    )
    return store, ctx, versions, health, probe


def _closures(store: Any) -> list[tuple[str, str | None]]:
    with store.engine.connect() as conn:
        return [
            (row.reason, row.escalation_cause)
            for row in conn.execute(
                select(lease_closures.c.reason, lease_closures.c.escalation_cause).where(
                    lease_closures.c.runner_id == FIXTURE_RUNNER_ID
                )
            ).all()
        ]


def test_a_spawn_refused_for_a_changed_version_relaunches_once_on_the_version_just_observed(tmp_path: Path):
    """An in-range change refuses the first launch only: the relaunch runs on the version observed afresh, records
    that version, and spends nothing. Health is recalculated even when the version reads back unchanged."""
    store, ctx, _versions, health, probe = _version_change_rig(tmp_path, refusals=1)

    Spawner(ctx).spawn(
        "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
    )

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == "sess-a"
    with store.engine.connect() as conn:
        recorded = (
            conn.execute(select(lease_spawns.c.harness_version).where(lease_spawns.c.runner_id == FIXTURE_RUNNER_ID))
            .scalars()
            .all()
        )
    assert recorded == ["2.2.0"]
    assert _closures(store) == []
    health.refresh(CLAUDE_CODE_HARNESS_ID, adapter=_ResolvesAll(), observed_version="2.1.4")
    assert probe.calls == 2


def test_a_spawn_refused_again_on_relaunch_escalates_its_lease_unspent(tmp_path: Path):
    """A refusal the relaunch repeats escalates the minted lease in place, with its own cause and an unspent close,
    rather than raising for REAP to fail it as a retry. The version is still left to be observed afresh."""
    store, ctx, versions, health, probe = _version_change_rig(tmp_path, refusals=2)
    envelope = _build_envelope()

    Spawner(ctx).spawn("ch_1", envelope, [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test")

    assert store.active_lease_for_chunk("ch_1") is None
    assert _closures(store) == [("harness-version-refused", "harness-version-changed")]
    assert store.attempt_count("ch_1", envelope.node.node_id) == 0
    escalation = store.open_escalation_for_chunk("ch_1")
    assert escalation is not None and escalation.cause == "harness-version-changed"
    payload = json.loads(
        next(b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED and b.chunk_id == "ch_1").payload
    )
    assert "2.2.0" in payload["detail"] and "restart the runner" in payload["detail"]
    events = [json.loads(b.payload) for b in store.pending_outbound() if b.kind == EVENT_RECORDED]
    assert [e["kind"] for e in events] == ["harness-version-changed"]
    assert events[0]["severity"] == "critical"
    assert versions.get(CLAUDE_CODE_HARNESS_ID, lambda: "2.3.0") == "2.3.0"
    health.refresh(CLAUDE_CODE_HARNESS_ID, adapter=_ResolvesAll(), observed_version="2.1.4")
    assert probe.calls == 2


def test_a_real_identity_handshake_failure_kills_the_launch_and_leaves_a_durably_provisional_lease(
    tmp_path: Path,
):
    """`Spawner.spawn`'s `WorkerIdentityError` branch — a real identity-handshake
    failure kills the group and marks the provisional generation failed, while the lease
    itself stays open (REAP's own sweep closes it as a retry)."""
    store = _store(tmp_path)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", identity_failures=1)
    probe = FakeProbe()
    ctx = make_context(store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    with pytest.raises(HarnessSpawnError):
        Spawner(ctx).spawn(
            "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
        )

    failing = harness.failing_identity_handles[0]
    assert failing.confirm_durable_calls == 1  # disarmed once the provisional record landed
    assert probe.killed_groups == [_HANDLE.pgid]  # the still-running group was killed outright

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.pid == _HANDLE.pid and lease.session_id is None  # open, still provisional

    with store.engine.connect() as conn:
        row = conn.execute(
            select(lease_spawns.c.session_id, lease_spawns.c.identity_failed_at).where(
                lease_spawns.c.lease_id == lease.lease_id, lease_spawns.c.runner_id == FIXTURE_RUNNER_ID
            )
        ).one()
    assert row.session_id is None
    assert row.identity_failed_at is not None  # the provisional generation is durably closed unidentified
    (event,) = [json.loads(b.payload) for b in store.pending_outbound() if b.kind == EVENT_RECORDED]
    assert event["kind"] == "command-failed"
    assert event["detail"] == {"command": "await worker identity", "stderr_tail": "fake: identity never arrived"}


@pytest.mark.parametrize(("configured", "awaited"), [(None, 60.0), (7.5, 7.5)])
def test_a_spawn_waits_the_configured_identity_timeout_for_its_session_id(
    tmp_path: Path, configured: float | None, awaited: float
):
    """The identity handshake is bounded by `[harness] identity_timeout_seconds`, its declared default when unset."""
    store = _store(tmp_path)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", identity_failures=1)
    config = LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID)
    if configured is not None:
        config = replace(config, harness_identity_timeout_seconds=configured)
    ctx = make_context(
        store, hub=FakeHub(), provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe(), config=config
    )

    with pytest.raises(HarnessSpawnError):
        Spawner(ctx).spawn(
            "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
        )

    assert harness.failing_identity_handles[0].awaited_timeouts == [awaited]


def test_reap_closes_a_provisional_generation_left_by_an_identity_failure(tmp_path: Path):
    """REAP's own provisional-generation branch: a lease with a durable pid but no
    identified session is neither `pid is None` (a plain orphan) nor a live, beating worker —
    it is closed via `Attempt.fail`, consuming a retry, exactly as an orphan is."""
    store = _store(tmp_path)
    hub = FakeHub()
    harness = FakeHarness(handle=_HANDLE, verdict="pass", identity_failures=1)
    probe = FakeProbe()
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    with pytest.raises(HarnessSpawnError):
        Spawner(ctx).spawn(
            "ch_1", _build_envelope(), [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")], via="test"
        )
    provisional = store.active_lease_for_chunk("ch_1")
    assert provisional is not None
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub.envelopes["ch_1"] = _build_envelope()  # requeue's own idempotent re-read

    Reap(ctx).run()

    # The prior generation stays durably closed-unidentified — REAP never leaves it ambiguous.
    with store.engine.connect() as conn:
        row = conn.execute(
            select(lease_spawns.c.identity_failed_at).where(
                lease_spawns.c.lease_id == provisional.lease_id, lease_spawns.c.runner_id == FIXTURE_RUNNER_ID
            )
        ).one()
    assert row.identity_failed_at is not None

    # The failed attempt consumed a retry: a fresh lease replaced it, this time identified
    # (the fake's one scripted identity failure is spent).
    new_lease = store.active_lease_for_chunk("ch_1")
    assert new_lease is not None and new_lease.lease_id != provisional.lease_id
    assert new_lease.session_id == _HANDLE.session_id
    assert store.attempt_count("ch_1", "nd_build") == 2


def test_reap_stalled_but_alive_worker(tmp_path: Path):
    """A live worker whose heartbeat has gone stale is reaped as stalled."""
    store = _store(tmp_path)
    _seed_running_lease(store)  # created_at = _NOW, pid 100 alive
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    later = _NOW + HUNG_AFTER + timedelta(minutes=5)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=999, process_start_time="start-999", pgid=999), verdict="pass"
    )
    probe = FakeProbe(alive={_ALIVE})  # pid 100 is still alive
    ctx = make_context(
        store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe, clock=FixedClock(later)
    )

    Reap(ctx).run()

    assert 100 in probe.killed  # the stalled worker was killed (best-effort hygiene)
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.lease_id != "lease_1"  # requeued as a fresh attempt
    assert lease.epoch == 2


def test_reap_leaves_fresh_beating_worker(tmp_path: Path):
    """A live worker inside the staleness window is left running."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    soon = _NOW + timedelta(minutes=1)  # well within the threshold
    hub = FakeHub()
    probe = FakeProbe(alive={_ALIVE})
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
        clock=FixedClock(soon),
    )

    Reap(ctx).run()

    assert probe.killed == []
    survivor = store.active_lease_for_chunk("ch_1")
    assert survivor is not None and survivor.lease_id == "lease_1"  # untouched


def test_reap_leaves_exited_worker_for_advance(tmp_path: Path):
    """An exited (dead-pid) worker is ADVANCE's exit-is-done, not REAP's."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    later = _NOW + HUNG_AFTER + timedelta(minutes=5)  # heartbeat is stale
    hub = FakeHub()
    probe = FakeProbe(alive=set())  # pid 100 has exited
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
        clock=FixedClock(later),
    )

    Reap(ctx).run()

    assert probe.killed == []  # not reaped — exit-is-done belongs to ADVANCE
    survivor = store.active_lease_for_chunk("ch_1")
    assert survivor is not None and survivor.lease_id == "lease_1"


@pytest.mark.parametrize(("workspace_root", "expected_cwd"), [("/ws", "/ws"), ("", "/ws/e1")])
def test_retries_exhausted_escalates_and_holds_envs(tmp_path: Path, workspace_root: str, expected_cwd: str):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()  # retries_max = 2
    # A runtime dir with whitespace — proves the composed wrapped command
    # stays shell-safe (shlex.quote) rather than merely happening to work on a plain path.
    runner_dir = "/tmp/runner dir/r1"
    config = LoopConfig(
        runner_name="r1",
        runner_id="rn_1",
        bindings=serving(),
        agents=1,
        runner_dir=runner_dir,
    )
    # Three verdict-less attempts: attempt 1 & 2 requeue, attempt 3 escalates.
    provider = FakeProvider({"e1": "/ws/e1"})
    for i in range(1, 4):
        handle = WorkerHandle(session_id=f"sess-{i}", pid=300 + i, process_start_time=f"start-{i}", pgid=300 + i)
        harness = FakeHarness(handle=handle, verdict=None)
        ctx = make_context(
            store,
            hub=hub,
            provider=provider,
            harness=harness,
            probe=FakeProbe(),
            config=config,
            spawn_root=workspace_root,
        )
        if i == 1:
            _seed_running_lease(store, pid=300, start="start-0")
        Advance(ctx).run()  # launches the detached elicitation
        Advance(ctx).run()  # collects it — verdict-less -> fails -> retries/escalates

    assert store.active_lease_for_chunk("ch_1") is None  # no more retries
    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    assert store.held_environment_ids() == ["e1"]  # envs held for takeover
    assert provider.released == []
    # The buffered escalation.recorded carries the pasteable takeover command;
    # the flusher reports it up to POST /events, where the fleet derives needs_human.
    payload = json.loads(escalations[0].payload)
    assert payload["chunk_id"] == "ch_1"
    assert payload["cause"] == "retries-exhausted"
    assert payload["detail"].startswith("retries 2 of 2 used; last failure: ")
    escalation = store.open_escalation_for_chunk("ch_1")
    assert escalation is not None
    assert escalation.cause == "retries-exhausted"
    # It resumes from the session's own spawn cwd, where a directory-scoped harness finds it.
    takeover_command = payload["takeover_command"]
    assert takeover_command.startswith(f"cd {expected_cwd} &&") and "--resume" in takeover_command
    # The wrapped, supported entry point — composed under the same guard,
    # alongside the raw fallback above.
    wrapped = payload["wrapped_takeover_command"]
    assert wrapped == f"winter runner takeover ch_1 --dir {shlex.quote(runner_dir)} --runner r1"
    # shlex.quote round-trips: splitting the composed command back out yields the
    # original whitespace-bearing runner_dir verbatim, not a truncated/mangled token.
    argv = shlex.split(wrapped)
    assert argv[argv.index("--dir") + 1] == runner_dir


def test_escalation_resumes_under_the_lease_stamps_and_carries_no_wrap_without_a_runner_dir(tmp_path: Path):
    """The raw command resumes in the configuration the lease was minted with, and an unknown
    runner dir leaves the wrapped command empty rather than absent."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
                resolved_model="stamped-model",
                resolved_effort="high",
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
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    config = LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, runner_dir="")
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
    )

    Attempt(ctx, lease).close_escalated(_NOW, cause=EscalationCause.RETRIES_EXHAUSTED, detail="retries 2 of 2 used")

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["takeover_command"].endswith("--resume sess-a --model stamped-model --effort high")
    assert payload["wrapped_takeover_command"] == ""


@pytest.mark.parametrize(
    ("passed", "locally_paused", "escalated"),
    [(True, False, False), (False, True, True), (None, True, False), (None, False, True)],
)
def test_an_exhausted_failure_defers_on_the_brake_it_was_handed_over_the_stores(
    tmp_path: Path, passed: bool | None, locally_paused: bool, escalated: bool
):
    """A brake handed to the attempt decides alone; only without one does the store's fresh
    local brake decide whether the exhausted escalation waits."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=0,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    if locally_paused:
        record_local_pause_in_unit(
            store,
            paused=True,
            at=_NOW,
            by="operator",
            report_kind=RUNNER_LOCALLY_PAUSED,
            report_payload=json.dumps({"runner_id": FIXTURE_RUNNER_ID, "by": "operator"}),
        )
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1", status=ChunkStatus.RUNNING, latest_epoch=1, route_runner_id=FIXTURE_RUNNER_ID
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=FakeProbe(),
    )
    lease = store.active_lease("lease_1")
    assert lease is not None

    Attempt(ctx, lease, braked=passed).fail(reason=LeaseClosureReason.REAPED, via="test")

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == (1 if escalated else 0)
    assert (store.active_lease("lease_1") is None) is escalated  # a deferral leaves the lease open


def test_escalation_without_a_session_composes_neither_takeover_command(tmp_path: Path):
    """A lease escalated before it ever recorded a session (`session_id` still `None`)
    composes no takeover command at all — with nothing to resume there is no raw command
    to build, so nothing for the wrapped verb to wrap either."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id is None  # never spawned

    hub = FakeHub()
    config = LoopConfig(
        runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, runner_dir="/tmp/runner-dir"
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
    )

    Attempt(ctx, lease).close_escalated(_NOW, cause=EscalationCause.RETRIES_EXHAUSTED, detail="retries 2 of 2 used")

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["takeover_command"] == ""
    assert payload["wrapped_takeover_command"] == ""


def test_escalation_with_a_session_but_no_binding_composes_neither_takeover_command(tmp_path: Path):
    """A lease with a recorded session that was never bound to an environment composes
    neither command and raises nothing: `and bindings` guards the `IndexError`. The
    *released*-binding shape is its own case below."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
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
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == "sess-a"  # spawned, but no binding recorded

    hub = FakeHub()
    config = LoopConfig(
        runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, runner_dir="/tmp/runner-dir"
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
    )

    Attempt(ctx, lease).close_escalated(_NOW, cause=EscalationCause.RETRIES_EXHAUSTED, detail="retries 2 of 2 used")

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["takeover_command"] == ""
    assert payload["wrapped_takeover_command"] == ""


def test_escalation_after_its_bindings_were_released_still_escalates(tmp_path: Path):
    """The doubted state built the way the funnel reaches it: a binding recorded
    and then *released*, as `abandon` releases it. It escalates anyway — the chunk still needs a
    human — and warns which of `humans/escalation.md`'s origins produced a command-less escalation."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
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
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_NOW)
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id == "sess-a"
    assert store.bindings_for_chunk("ch_1") == []  # released, not merely never bound

    config = LoopConfig(
        runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, runner_dir="/tmp/runner-dir"
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
    )

    with capture_logs() as logs:
        Attempt(ctx, lease).close_escalated(_NOW, cause=EscalationCause.RETRIES_EXHAUSTED, detail="retries 2 of 2 used")

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["chunk_id"] == "ch_1"
    assert payload["takeover_command"] == ""
    assert payload["wrapped_takeover_command"] == ""
    # The fields, not the prose, are what tell a released binding apart from a lease that
    # never had a session — the two origins `humans/escalation.md` §What each origin carries keeps distinct.
    warned = [entry for entry in logs if entry["event"] == "escalating with no takeover command"]
    assert len(warned) == 1
    assert warned[0]["log_level"] == "warning"
    assert warned[0]["has_session"] is True
    assert warned[0]["bound_envs"] == 0


# Per-chunk spend cap


def _cap_config(cap: float | None, runner_dir: str = "/tmp/runner-dir"):
    return LoopConfig(
        runner_name="r1",
        runner_id=FIXTURE_RUNNER_ID,
        bindings=serving(),
        agents=1,
        chunk_cap_usd=cap,
        runner_dir=runner_dir,
    )


def test_cost_cap_parks_needs_human_at_next_step_boundary(tmp_path: Path):
    """Crossing the cap parks the chunk `needs_human` instead of spawning its next attempt."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)  # over the $5 cap
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()  # the attempt finishes — launches the detached elicitation
    Advance(ctx).run()  # collects it — the completion is buffered, not yet applied
    Pull(ctx).run()  # the flush applies it (NEXT); the cap check runs at that boundary and parks

    # No next attempt spawned — the cap parked before `Spawner.spawn`, not by killing anyone.
    assert harness.spawns == []
    assert store.active_lease_for_chunk("ch_1") is None
    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["chunk_id"] == "ch_1"
    assert payload["cause"] == "spend-cap"
    assert payload["detail"] == "spend cap $5.00 reached (spend $7.00)"
    # The takeover resumes the just-finished attempt's own session — a human's entry point
    # back into the chunk, the same shape a retries-exhausted escalation carries.
    assert payload["takeover_command"].startswith("cd /ws/e1 &&") and "--resume sess-a" in payload["takeover_command"]
    # The cap-park caller shares the same composition-root `ctx` as every other
    # `Attempt.escalate` call — with `runner_dir` configured, it composes a real wrapped command.
    assert payload["wrapped_takeover_command"] == "winter runner takeover ch_1 --dir /tmp/runner-dir --runner r1"
    # Envs stay held for the takeover; nothing was released on a cap park.
    assert store.held_environment_ids() == ["e1"]


def test_cost_cap_buffers_its_escalation_inside_the_escalated_closure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The spend-cap park closes the lease and buffers its escalation in one transaction, so
    no crash between the two can leave a closed-escalated lease the hub never hears about."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )
    closures: list[tuple[str, list[str]]] = []
    real = store.record_closure

    def spy(**kwargs: Any) -> list[int]:
        closures.append((kwargs["reason"], [fact.kind for fact in kwargs.get("facts", ())]))
        return real(**kwargs)

    monkeypatch.setattr(store, "record_closure", spy)

    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()

    assert closures == [("escalated", [ESCALATION_RECORDED])]


def test_cost_cap_escalation_reads_open_locally(tmp_path: Path):
    """The spend-cap escalation is derivable here like any other: the capped lease closes
    escalated with its cause recorded, so requeue, the panel, and the escalation-mint guard see it."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()

    escalation = store.open_escalation_for_chunk("ch_1")
    assert escalation is not None and escalation.cause == "spend-cap"


def test_cost_cap_park_leaves_wrapped_empty_without_runner_dir(tmp_path: Path):
    """A cap park with no `runner_dir` configured composes the raw fallback normally but
    leaves the wrapped command empty, same as any other `Attempt.escalate` caller — there is no
    runtime dir to fill `--dir` with."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)  # over the $5 cap
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0, runner_dir=""),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    payload = json.loads(escalations[0].payload)
    assert payload["takeover_command"].startswith("cd /ws/e1 &&") and "--resume sess-a" in payload["takeover_command"]
    assert payload["wrapped_takeover_command"] == ""


def test_cost_cap_park_does_not_consume_a_retry(tmp_path: Path):
    """A cap park is not a failed attempt: the next node's attempt count stays at zero — a
    later resume mints its first real attempt at that node, not a second one."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    assert store.attempt_count("ch_1", "nd_review") == 0  # no lease ever minted for the next node


def test_cost_cap_never_kills_a_live_worker(tmp_path: Path):
    """The cap is checked between attempts only: a chunk still mid-attempt (worker alive)
    is left running untouched even though the hub already reports it over cap."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=99.0)  # far over cap, but the worker is alive
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe(alive={_ALIVE})  # the worker is still running
    ctx = make_context(
        store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe, config=_cap_config(5.0)
    )

    Advance(ctx).run()

    # ADVANCE never even looked at this lease — still running, no judgement, no park.
    assert harness.judged == []
    assert [b.kind for b in store.pending_outbound()] == ["lease.minted"]
    assert store.active_lease_for_chunk("ch_1") is not None
    assert probe.killed == []


def test_cost_cap_under_cap_continues_normally(tmp_path: Path):
    """Spend below the cap spawns the next node exactly as an uncapped runner would."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=1.0)  # well under the $5 cap
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review" and lease.epoch == 2
    assert ESCALATION_RECORDED not in [b.kind for b in store.pending_outbound()]


def test_cost_cap_absent_never_parks_regardless_of_spend(tmp_path: Path):
    """`chunk_cap_usd` unset (today's default) never parks a chunk, however much it spent."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=9999.0)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review"
    assert ESCALATION_RECORDED not in [b.kind for b in store.pending_outbound()]


def test_cost_cap_partial_total_trips_the_lower_bound_and_logs_partial(tmp_path: Path):
    """A row with neither amount makes the total PARTIAL (a lower bound); the cap still trips on
    that lower bound, and the escalation detail marks it ``+`` so an operator reading the
    takeover is never told a partial total is the whole spend."""
    from structlog.testing import capture_logs

    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=5.0, cost_partial=True)  # exactly at the cap, partial
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    with capture_logs() as captured:
        Pull(ctx).run()

    assert store.active_lease_for_chunk("ch_1") is None  # parked despite being only a lower bound
    escalations = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED]
    assert len(escalations) == 1
    park_events = [e for e in captured if "spend cap exceeded" in e.get("event", "")]
    assert len(park_events) == 1
    assert park_events[0]["cost_partial"] is True
    escalate_events = [e for e in captured if e.get("event", "").startswith("escalated to needs-human")]
    assert len(escalate_events) == 1
    assert escalate_events[0]["detail"] == "spend cap $5.00 reached (spend $5.00+)"
    payload = json.loads(escalations[0].payload)
    assert payload["cause"] == "spend-cap" and payload["detail"] == "spend cap $5.00 reached (spend $5.00+)"


def test_cost_cap_trips_on_the_estimate(tmp_path: Path):
    """A subscription row carries an estimate but no billed cost: the cap reads billed plus
    estimated, so an estimate alone carries the spend past it, and the detail marks the
    figure ``~`` — never ``+``, since every row carries an amount."""
    from structlog.testing import capture_logs

    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=2.0, estimated_cost_usd=3.0)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )

    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    with capture_logs() as captured:
        Pull(ctx).run()

    assert store.active_lease_for_chunk("ch_1") is None
    escalate_events = [e for e in captured if e.get("event", "").startswith("escalated to needs-human")]
    assert len(escalate_events) == 1
    assert escalate_events[0]["detail"] == "spend cap $5.00 reached (spend ~$5.00)"


def test_cost_cap_raised_then_requeued_resumes_normally(tmp_path: Path):
    """A capped-then-requeued chunk resumes normally once the cap is raised — no special
    un-park logic beyond the standard requeue path FILL's interrupted-claim reconciler
    already drives."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(5.0),
    )
    Advance(ctx).run()
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()
    assert store.active_lease_for_chunk("ch_1") is None  # parked

    # The operator raises the cap and requeues at the hub: `running` with a live route
    # and no active lease — exactly FILL's interrupted-claim shape.
    hub.envelopes["ch_1"] = next_env
    hub.chunks["ch_1"] = _chunk_with_cost(cost_usd=7.0, status=ChunkStatus.RUNNING, route_runner_id="r1")
    ctx2 = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=_cap_config(100.0),  # raised well above the $7 spend
        clock=FixedClock(_NOW + timedelta(seconds=1)),
    )

    record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW + timedelta(seconds=1))
    Fill(ctx2).run()  # the explicit local requeue resumes the current node

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review"
    assert len(harness.spawns) == 1


# Full happy path across ticks


def test_full_happy_path_across_ticks(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    hub.envelopes["ch_1"] = env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    wt = FakeWorktreeGit()
    probe = FakeProbe(alive={_ALIVE})  # worker alive during tick 1
    clock = FixedClock(_NOW)
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=probe, worktree_git=wt, clock=clock)

    # Tick 1: FILL claims + spawns (buffers lease.minted); the worker is alive.
    tick(ctx)
    assert store.active_lease_for_chunk("ch_1") is not None
    assert hub.completions == []

    # The worker finishes and exits.
    probe.alive.clear()

    # Tick 2: PULL flushes lease.minted; ADVANCE finds the exited worker and launches
    # the detached elicitation — not yet judged.
    tick(ctx)
    assert [f.kind for f in hub.pushed] == [LEASE_MINTED]
    assert hub.completions == []
    assert store.active_lease_for_chunk("ch_1") is not None  # awaiting the collect pass

    # Tick 3: PULL has nothing new to flush yet; ADVANCE collects the elicitation (the
    # fake pid reads dead by default) and buffers the completion.
    tick(ctx)
    assert hub.completions == []
    assert store.active_lease_for_chunk("ch_1") is not None  # awaiting flush

    # Tick 4: PULL flushes the completion -> deliver hub node; envs held.
    tick(ctx)
    assert len(hub.completions) == 1
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.held_environment_ids() == ["e1"]

    # The hub's merge queue lands the delivery; nothing left to peek.
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.DONE,
        latest_epoch=1,
    )
    hub.queue = []

    # Tick 5: the hub-node poll sees `done` and releases the environment.
    tick(ctx)
    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []
    assert store.live_tenure_chunk_ids() == []


def test_spawn_prefixes_static_workspace_prompt_and_sets_workspace_root(tmp_path: Path):
    """The preamble carries the workspace root (spawn cwd) and the static config prompt."""
    store = _store(tmp_path)
    hub = FakeHub()
    env = _build_envelope()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1",
            runner_id="rn_1",
        ),
        spawn_root="/ws",
        workspace_prompt="STATIC-PROMPT",
    )

    Fill(ctx).run()

    _, preamble = harness.spawns[0]
    assert preamble.workspace_root == "/ws"
    # Layer 1 (the baked blizzard preamble, since runner_prompt is unset) leads,
    # followed by the static workspace prompt.
    assert preamble.prompt_prefix.startswith(f"{DEFAULT_BLIZZARD_PREAMBLE}\n\nSTATIC-PROMPT\n\n")
    assert "| environment name | `e1` |" in preamble.prompt_prefix


def _engine_for(tmp_path: Path):
    """A migrated engine for the counting store below (mirrors `make_store`)."""
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    runner_metadata.create_all(engine)
    return engine


class _CountingPreambleStore(SqlAlchemyRunnerStore):
    """The real store with one read counted — a subclass, not a hand-written
    double, so every other method the loop touches keeps its genuine behaviour."""

    def __init__(self, engine: Engine, errors: RunnerStoreErrorFactory) -> None:
        super().__init__(engine, errors)
        self.fingerprint_reads: list[str] = []

    def session_preamble_fingerprint(self, session: SessionReference) -> PreambleFingerprint | None:
        self.fingerprint_reads.append(session.session_id)
        return super().session_preamble_fingerprint(session)


def test_prior_preamble_is_read_only_when_the_spawn_resumes(tmp_path: Path):
    """The lookup is resume-**gated**, not merely resume-shaped: hoisting
    the read above the `resume_from` check passes every other test here (a fresh session
    has no prior row *yet*) but silently elides prose once a session id is reused."""
    store = _CountingPreambleStore(_engine_for(tmp_path), runner_store_errors())
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    build_env = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, session=SessionMode.RESUME, session_source="build"
    )

    # --- A fresh spawn: first arrival at `build`, nothing to resume.
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", build_env)
    harness1 = FakeHarness(
        handle=WorkerHandle(session_id="sess-build-1", pid=100, process_start_time="start-100", pgid=100),
        verdict="pass",
    )
    ctx1 = make_context(store, hub=hub, provider=provider, harness=harness1, probe=FakeProbe(), clock=FixedClock(_NOW))
    Fill(ctx1).run()

    assert harness1.resume_froms == [None]
    assert store.fingerprint_reads == []  # never looked one up

    # --- A resumed spawn: build re-entered on its own prior session.
    hub.envelopes["ch_1"] = build_env
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=build_env)]
    harness2 = FakeHarness(
        handle=WorkerHandle(session_id="sess-build-1", pid=200, process_start_time="start-200", pgid=200),
        verdict="pass",
    )
    ctx2 = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness2,
        probe=FakeProbe(),
        clock=FixedClock(_NOW + timedelta(minutes=1)),
    )
    Advance(ctx2).run()  # launches the detached elicitation
    Advance(ctx2).run()  # collects it — the fake pid reads dead by default
    Pull(ctx2).run()

    assert harness2.resume_froms == ["sess-build-1"]
    assert store.fingerprint_reads == ["sess-build-1"]  # exactly one, for the resumed session


def test_advance_harvests_git_commits_from_every_bound_environment(tmp_path: Path):
    """A chunk holding two environments has a worktree of the same repo in each. Reading
    only the first binding would drop the second env's work with no error at all, so the
    harvest spans every binding, verified against its own environment's origin."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_binding(chunk_id="ch_1", environment_id="e2", workdir="/ws/e2", bound_at=_NOW, workspace_id="ws1")
    for env, commit in (("e1", "aaa111"), ("e2", "bbb222")):
        seed_git_commit_declaration(
            store,
            lease_id="lease_1",
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=1,
            environment_id=env,
            repo="toy-api",
            branch=f"feat/from-{env}",
            commit=commit,
            declared_at=_NOW,
        )
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider(
        {"e1": "/ws/e1", "e2": "/ws/e2"},
        repos={
            "e1": [("toy-api", "file:///origins/toy-api.git")],
            "e2": [("toy-api", "file:///origins/toy-api.git")],
        },
    )
    wt = FakeWorktreeGit()
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        worktree_git=wt,
    )

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    # Both envs' declarations were checked, in each of the launch and collect passes —
    # see the re-verification note on `test_advance_buffers_completion_...`.
    assert len(wt.verified_calls) == 4
    _chunk_id, submission = hub.completions[0]
    branches = sorted(a.branch_name or "" for a in submission.artifacts if a.kind is ArtifactKind.GIT_COMMIT)
    assert branches == ["feat/from-e1", "feat/from-e2"]
    reports = [json.loads(f.payload_text) for f in hub.pushed if f.kind == EVENT_RECORDED]
    failed = [r for r in reports if r["kind"] == "command-failed" and "converge" in r["detail"]["command"]]
    assert failed, "disagreeing pointers must be reported"
    assert "'e1'" in failed[0]["detail"]["stderr_tail"] and "'e2'" in failed[0]["detail"]["stderr_tail"]


def _two_env_commit_submission(tmp_path: Path, *, origins: dict[str, str], commits: dict[str, str]):
    """Drive the harvest for a chunk holding ``e1`` and ``e2``, each declaring ``toy-api`` at
    ``commits[env]`` against ``origins[env]``; returns the submitted pointers and the hub."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_binding(chunk_id="ch_1", environment_id="e2", workdir="/ws/e2", bound_at=_NOW, workspace_id="ws1")
    for env in ("e1", "e2"):
        seed_git_commit_declaration(
            store,
            lease_id="lease_1",
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=1,
            environment_id=env,
            repo="toy-api",
            branch="feat/x",
            commit=commits[env],
            declared_at=_NOW,
        )
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.HUB_NODE_TAKEN)]
    provider = FakeProvider(
        {"e1": "/ws/e1", "e2": "/ws/e2"},
        repos={env: [("toy-api", origins[env])] for env in ("e1", "e2")},
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
    )
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()
    _chunk_id, submission = hub.completions[0]
    return [a for a in submission.artifacts if a.kind is ArtifactKind.GIT_COMMIT], hub


def test_agreeing_pointers_from_two_envs_converge_to_one_named_by_identity(tmp_path: Path):
    pointers, _hub = _two_env_commit_submission(
        tmp_path,
        origins={"e1": "git@github.com:acme/toy-api.git", "e2": "https://github.com/acme/toy-api"},
        commits={"e1": "aaa111", "e2": "aaa111"},
    )

    assert [(a.name, a.repo) for a in pointers] == [("acme/toy-api", "toy-api")]


def test_one_name_at_two_owners_submits_two_identities(tmp_path: Path):
    pointers, _hub = _two_env_commit_submission(
        tmp_path,
        origins={"e1": "https://github.com/owner-a/toy-api", "e2": "https://github.com/owner-b/toy-api"},
        commits={"e1": "aaa111", "e2": "aaa111"},
    )

    assert sorted(a.name for a in pointers) == ["owner-a/toy-api", "owner-b/toy-api"]


def test_pull_registers_every_declared_redirect_uri(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    uris = (
        "http://127.0.0.1:8431/api/auth/callback",
        "https://tailnet.example:8431/api/auth/callback",
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1",
            runner_id="rn_1",
            public_url="http://127.0.0.1:8431",
            redirect_uris=uris,
        ),
    )

    Pull(ctx).run()

    assert hub.registered_redirect_uris == [uris]
    assert hub.registered_urls == ["http://127.0.0.1:8431"]


def test_pull_sends_a_deterministic_single_binding_capability_snapshot(tmp_path: Path):
    # A registry holding one available binding (today's only shape) always names it the
    # default — no separate runner config key decides this.
    store = _store(tmp_path)
    hub = FakeHub()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.harness_version = "1.2.3"
    harness.tier_ids = ("blizzard:frontier", "blizzard:advanced", "blizzard:basic")
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
    )

    Pull(ctx).run()

    assert hub.registered_capabilities == [
        (
            HarnessCapability(
                harness_id="claude_code",
                version="1.2.3",
                tiers=["blizzard:frontier", "blizzard:advanced", "blizzard:basic"],
                default=True,
            ),
        )
    ]


def test_pull_sends_every_declared_subscription_including_a_sampler_less_one(tmp_path: Path):
    """The roster the runner pushes carries every declaration in ``ctx.subscriptions``,
    including one whose provider binds no sampler (declared, unsampled)."""
    store = _store(tmp_path)
    hub = FakeHub()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        subscriptions=(
            ResolvedSubscription(
                slug="anthropic",
                name="Anthropic",
                provider="anthropic",
                sample_interval_seconds=300,
                unconfirmed_grace_seconds=3600,
                assumed_reset_seconds=1800,
            ),
            ResolvedSubscription(
                slug="probe",
                name="Probe",
                provider="none-such",
                sample_interval_seconds=300,
                unconfirmed_grace_seconds=3600,
                assumed_reset_seconds=1800,
            ),
        ),
    )

    Pull(ctx).run()

    assert hub.registered_subscriptions == [
        (
            SubscriptionDeclaration(slug="anthropic", name="Anthropic", provider="anthropic"),
            SubscriptionDeclaration(slug="probe", name="Probe", provider="none-such"),
        )
    ]


def test_pull_registers_the_gates_this_runner_imposes(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=LoopConfig(
            runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, gates=("build", "review")
        ),
    )

    Pull(ctx).run()

    assert hub.registered_gates == [("build", "review")]


def test_one_tick_probes_each_bound_harnesss_version_once_for_every_snapshot_it_sends(tmp_path: Path):
    """Building a snapshot spawns each binding's binary for its version, and a tick sends
    one with PULL's registration and again with every FILL claim attempt's peek — so the
    snapshot is memoized per tick and the probe runs once, not once per outbound call."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = []  # nothing claimable — FILL still peeks, carrying capabilities
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({}), harness=harness, probe=FakeProbe())

    tick(ctx)

    assert harness.version_probes == 1, "a tick re-probed the harness binary per outbound call"
    # Both outbound calls still carry the snapshot — the memo hoists the probe, never the send.
    assert hub.registered_capabilities, "PULL sent no capability snapshot"
    assert hub.peek_queue_requests and hub.peek_queue_requests[-1].capabilities, "FILL peeked without capabilities"


def test_harness_version_observation_is_requested_each_tick(tmp_path: Path):
    """Each tick asks the adapter; binary evidence is cached underneath the adapter."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = []  # nothing claimable — FILL still peeks, carrying capabilities
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    clock = FixedClock(datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC))
    versions = HarnessVersionCache(clock=clock)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({}),
        harness=harness,
        probe=FakeProbe(),
        clock=clock,
        harness_versions=versions,
    )

    tick(ctx)
    tick(ctx)
    assert harness.version_probes == 2

    clock.advance(timedelta(seconds=HARNESS_VERSION_REFRESH_SECONDS + 1))
    tick(ctx)
    assert harness.version_probes == 3
