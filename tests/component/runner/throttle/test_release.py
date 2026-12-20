"""Giving a gate-parked chunk back: whether a runner offers, the offer letting go only on the hub's acceptance, the
HTTP client's reading of each answer, and the three call sites — a held chunk's next node, an adopted claim, and a
usage-limited park."""

from __future__ import annotations

import dataclasses
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    ReleaseCall,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    serving,
    usage_limit_mark,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_local_pause_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import USAGE_RECORDED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.usage import UsageLimit, UsageSample
from winter_fleet.runner.hub.internal.http_hub import HttpHubClient
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.claim import InterruptedClaims
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk, offer_between_steps
from winter_fleet.runner.lifecycle.spawn import Environments, Spawner
from winter_fleet.runner.loop.context import LoopConfig, LoopContext, ResolvedSubscription
from winter_fleet.runner.loop.steps import Advance
from winter_fleet.runner.node_steps.chunk_state import ChunkPause, ChunkState
from winter_fleet.runner.throttle.pause import USAGE_LIMIT_PARK_CAUSE, RunnerBrakes
from winter_fleet.runner.throttle.settings import HoldOrRelease, ThrottleSettings
from winter_fleet.runner.throttle.usage_limits import FloorClear
from winter_fleet.wire.chunk import CHUNK_NOT_FOUND
from winter_fleet.wire.release import RELEASE_REFUSAL
from winter_fleet.wire.route import ROUTE_NOT_HELD

_NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
_SLUG = "team-plan"
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]
_ON_DECLINE = ThrottleSettings(on_decline=HoldOrRelease.RELEASE)
_ON_USAGE_LIMIT = ThrottleSettings(on_usage_limit=HoldOrRelease.RELEASE)


# --- the HTTP client -------------------------------------------------------------------------------------------------


def _http(status: int, seen: list[httpx2.Request] | None = None) -> HttpHubClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        kinds = {409: RELEASE_REFUSAL, 403: ROUTE_NOT_HELD, 404: CHUNK_NOT_FOUND}
        body = {"chunk_id": "ch_1", "released_id": 7} if status == 200 else {"type": kinds[status], "detail": "no"}
        return httpx2.Response(status, json=body)

    return HttpHubClient(httpx2.Client(base_url="http://hub.test", transport=httpx2.MockTransport(handler)))


# --- between steps ---------------------------------------------------------------------------------------------------


def _ctx(
    store: SqlAlchemyRunnerStore,
    hub: FakeHub,
    throttle: ThrottleSettings | None,
    *,
    harness: FakeHarness | None = None,
    stdout_dir: Path | None = None,
) -> LoopContext:
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness if harness is not None else FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=LoopConfig(
            runner_name="r1",
            runner_id=FIXTURE_RUNNER_ID,
            bindings=serving(),
            agents=1,
            subscription=_SLUG,
            throttle=throttle,
            worker_stdout_dir=str(stdout_dir) if stdout_dir is not None else "",
        ),
        subscriptions=(
            ResolvedSubscription(
                slug=_SLUG,
                name="Team",
                provider="anthropic",
                sample_interval_seconds=300,
                unconfirmed_grace_seconds=3600,
                assumed_reset_seconds=1800,
            ),
        ),
    )


def _hold_floor(ctx: LoopContext) -> None:
    ctx.host_stores.usage_limits.record_usage_limit_mark(_SLUG, usage_limit_mark(_NOW - timedelta(minutes=1)))


def _advanced_chunk(store: SqlAlchemyRunnerStore, hub: FakeHub, *, first_node_ran: bool = True) -> None:
    """``ch_1`` moved onto its second node while this runner held its environment, with no lease for that node — the
    first node's lease closed in this binding's tenure, or (``first_node_ran=False``) a claim no lease ever followed."""
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    if first_node_ran:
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
    store.set_route_token("ch_1", token="rtok", at=_NOW)
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        latest_epoch=2,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        route_id="route_1",
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES, epoch=2)


def test_a_held_chunk_is_released_after_confirming_the_declined_step_is_an_agent() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)

    HeldChunk(ctx, "ch_1").drive()

    assert hub.releases == [ReleaseCall("ch_1", 2, "rtok", "throttled")]
    assert hub.get_envelope_calls == ["ch_1"]
    assert store.held_environment_ids() == []
    assert store.list_active_leases() == []


@pytest.mark.parametrize("throttle", [None, ThrottleSettings(), _ON_USAGE_LIMIT])
def test_a_held_chunk_on_a_runner_set_to_hold_waits_holding_its_environment(
    throttle: ThrottleSettings | None,
) -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, throttle)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)

    HeldChunk(ctx, "ch_1").drive()

    assert hub.releases == []
    assert store.held_environment_ids() == ["e1"]
    assert store.list_active_leases() == []


def test_a_braked_runner_set_to_release_holds_its_chunk() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    record_local_pause_in_unit(store, paused=True, at=_NOW, by="operator", report_kind="", report_payload="")

    HeldChunk(ctx, "ch_1").drive()

    assert hub.releases == []
    assert store.held_environment_ids() == ["e1"]


def test_accepted_release_stops_spawn_even_when_local_cleanup_waits_for_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)

    @contextmanager
    def unavailable(_workspace_id: str) -> Generator[bool, None, None]:
        yield False

    monkeypatch.setattr(ctx.workspaces, "try_acquisition_lock", unavailable)
    assert offer_between_steps(ctx, hub.envelopes["ch_1"], epoch=2, via="advance") is True
    assert hub.releases == [ReleaseCall("ch_1", 2, "rtok", "throttled")]
    assert len(store.held_bindings()) == 1
    assert hub.get_envelope_calls == []


def test_an_admitted_step_on_a_runner_set_to_release_enters_its_node() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)

    HeldChunk(ctx, "ch_1").drive()

    assert hub.releases == []
    assert hub.get_envelope_calls == ["ch_1"]
    assert [lease.node_name for lease in store.list_active_leases()] == ["review"]


def test_a_refused_release_holds_and_the_step_waits_on_the_gate() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)
    hub.release_refused.add("ch_1")

    HeldChunk(ctx, "ch_1").drive()
    HeldChunk(ctx, "ch_1").drive()

    assert len(hub.releases) == 1
    assert store.held_environment_ids() == ["e1"]
    assert store.list_active_leases() == []


@pytest.mark.parametrize("status", [404, 409])
def test_refused_release_unfences_step_when_floor_clears(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)
    monkeypatch.setattr(hub, "release_throttled", _http(status).release_throttled)
    HeldChunk(ctx, "ch_1").drive()
    assert store.pending_binding_releases() == []
    assert store.list_active_leases() == []

    ctx.host_stores.usage_limits.record_floor_clear(_SLUG, FloorClear(cleared_at=_NOW, by="operator"))
    Advance(ctx).run()
    assert [lease.node_name for lease in store.list_active_leases()] == ["review"]


@pytest.mark.parametrize("status", [404, 409, 403])
def test_a_hub_answering_the_route_with_a_refusal_leaves_the_runner_holding(status: int) -> None:
    """A typed refusal leaves the runner holding its environments."""
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = dataclasses.replace(_ctx(store, hub, _ON_DECLINE), hub=_http(status))
    _advanced_chunk(store, hub)
    _hold_floor(ctx)

    assert offer_between_steps(ctx, hub.envelopes["ch_1"], epoch=2, via="advance") is True

    assert store.held_environment_ids() == ["e1"]


def test_an_adopted_claim_is_released_after_confirming_the_declined_step_is_an_agent() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub, first_node_ran=False)
    _hold_floor(ctx)

    InterruptedClaims(ctx).reconcile(braked=True)

    assert hub.releases == [ReleaseCall("ch_1", 2, "rtok", "throttled")]
    assert hub.get_envelope_calls == ["ch_1"]
    assert store.held_environment_ids() == []


@pytest.mark.parametrize("via", ["advance", "adopt"])
def test_interrupted_agent_to_shell_handoff_bypasses_model_quota(via: str) -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)
    held = store.identified_held_bindings("ch_1")
    envelope = hub.envelopes["ch_1"]
    hub.envelopes["ch_1"] = dataclasses.replace(
        envelope, node=dataclasses.replace(envelope.node, mode="shell"), epoch=1 if via == "adopt" else 2
    )
    if via == "adopt":
        hub.chunks["ch_1"] = dataclasses.replace(hub.chunks["ch_1"], latest_epoch=1)
        InterruptedClaims(ctx).reconcile(braked=True)
    else:
        HeldChunk(ctx, "ch_1").drive()

    assert hub.releases == []
    assert store.identified_held_bindings("ch_1") == held
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and store.shell_phase(lease.lease_id) is not None


def test_declined_agent_after_shell_resumes_on_the_same_binding_when_quota_returns() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub, first_node_ran=False)
    held = store.identified_held_bindings("ch_1")
    advanced = hub.chunks["ch_1"]
    hub.chunks["ch_1"] = dataclasses.replace(advanced, latest_epoch=0)
    check = make_envelope("ch_1", "check", node_id="nd_check", choices=_CHOICES, epoch=0)
    shell = dataclasses.replace(check, node=dataclasses.replace(check.node, mode="shell"))
    Spawner(ctx).enter_node("ch_1", shell, Environments(store.bindings_for_chunk("ch_1")).acquired, via="test")
    (lease,) = store.list_active_leases()
    OutboundDrain(ctx).run()
    assert store.shell_phase(lease.lease_id) == "admitted"
    store.record_closure(
        lease_id=lease.lease_id, chunk_id="ch_1", node_id="nd_check", reason="transitioned", closed_at=_NOW
    )
    hub.chunks["ch_1"] = advanced
    ctx.chunk_views.invalidate("ch_1")
    _hold_floor(ctx)

    Advance(ctx).run()
    assert hub.get_envelope_calls == ["ch_1"]
    assert hub.releases == []
    assert store.pending_binding_releases() == []
    assert store.identified_held_bindings("ch_1") == held
    assert store.list_active_leases() == []

    ctx.host_stores.usage_limits.record_floor_clear(_SLUG, FloorClear(cleared_at=_NOW, by="operator"))
    Advance(ctx).run()
    (review,) = store.list_active_leases()
    assert review.node_name == "review" and review.session is not None
    assert store.identified_held_bindings("ch_1") == held
    assert hub.releases == []


@pytest.mark.parametrize("route_ids", [["e1", "missing"], None])
def test_incomplete_shell_handoff_quarantines_the_remaining_binding_once(route_ids: list[str] | None) -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, _ON_DECLINE)
    _advanced_chunk(store, hub)
    _hold_floor(ctx)
    held = store.identified_held_bindings("ch_1")
    envelope = hub.envelopes["ch_1"]
    hub.envelopes["ch_1"] = dataclasses.replace(envelope, node=dataclasses.replace(envelope.node, mode="shell"))
    hub.chunks["ch_1"] = dataclasses.replace(hub.chunks["ch_1"], route_environment_ids=route_ids)

    InterruptedClaims(ctx).reconcile(braked=True)
    escalation = store.open_escalation_for_chunk("ch_1")
    assert escalation is not None
    InterruptedClaims(ctx).reconcile(braked=True)
    assert store.open_escalation_for_chunk("ch_1") == escalation
    assert store.quarantined_chunks() == {"ch_1"}
    assert store.identified_held_bindings("ch_1") == held
    assert store.list_active_leases() == []
    assert store.pending_binding_releases() == []
    assert hub.releases == []


def test_an_adopted_claim_on_a_runner_set_to_hold_is_entered_as_before() -> None:
    store, hub = make_store("sqlite://"), FakeHub()
    ctx = _ctx(store, hub, None)
    _advanced_chunk(store, hub, first_node_ran=False)

    InterruptedClaims(ctx).reconcile()

    assert hub.releases == []
    assert hub.get_envelope_calls == ["ch_1"]
    assert len(store.list_active_leases()) == 1


# --- a usage-limited park --------------------------------------------------------------------------------------------


def _parked_lease(
    tmp_path: Path, throttle: ThrottleSettings | None
) -> tuple[SqlAlchemyRunnerStore, FakeHub, LoopContext]:
    """``lease_1``'s worker exited usage-limited and parked, holding the floor of the subscription it spends."""
    store, hub = make_store(f"sqlite:///{tmp_path / 'runner.db'}"), FakeHub()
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
    store.set_route_token("ch_1", token="rtok", at=_NOW)
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        latest_epoch=1,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        route_id="route_1",
    )
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=2), detail="limited")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage=_SAMPLE)
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    (stdout_dir / "lease_1.1.stdout").write_text("<envelope>")
    ctx = _ctx(store, hub, throttle, harness=harness, stdout_dir=stdout_dir)
    Advance(ctx).run()
    assert store.pause_parked_lease_ids() == {"lease_1"}
    return store, hub, ctx


_SAMPLE = UsageSample(
    kind="spawn",
    model="claude-x",
    input_tokens=9,
    output_tokens=1,
    cache_read_tokens=0,
    cache_create_tokens=0,
    cost_usd=0.1,
)


def _usage(store: SqlAlchemyRunnerStore) -> list[object]:
    """The usage facts booked so far, buffered for the hub."""
    return [fact for fact in store.pending_outbound() if fact.kind == USAGE_RECORDED]


def _on_unpause(store: SqlAlchemyRunnerStore, ctx: LoopContext, *, ask_parked: bool = False) -> None:
    lease = store.active_lease("lease_1")
    assert lease is not None
    DormantSession(ctx, lease).on_unpause(
        store.open_pause_parks()["lease_1"],
        None,
        bindings=store.bindings_for_chunk("ch_1"),
        ask_parked=ask_parked,
        brakes=RunnerBrakes(local=False, hub=False),
    )


def test_a_usage_limited_park_is_released_booking_its_usage_and_closing_its_lease(tmp_path: Path) -> None:
    store, hub, ctx = _parked_lease(tmp_path, _ON_USAGE_LIMIT)
    assert store.open_pause_parks()["lease_1"].cause == USAGE_LIMIT_PARK_CAUSE

    _on_unpause(store, ctx)

    assert hub.releases == [ReleaseCall("ch_1", 1, "rtok", "usage-limited")]
    assert store.list_active_leases() == []
    assert store.pause_parked_lease_ids() == set()
    assert store.held_environment_ids() == []
    assert [(c.lease.lease_id, c.reason) for c in store.list_closed_leases(5)] == [("lease_1", "released")]
    assert store.attempt_count("ch_1", "nd_build") == 0  # no retry spent
    assert len(_usage(store)) == 1


def test_a_refused_usage_limited_release_books_once_and_stays_parked(tmp_path: Path) -> None:
    store, hub, ctx = _parked_lease(tmp_path, _ON_USAGE_LIMIT)
    hub.release_refused.add("ch_1")

    _on_unpause(store, ctx)
    _on_unpause(store, ctx)

    assert len(hub.releases) == 1
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.held_environment_ids() == ["e1"]
    assert len(_usage(store)) == 1


@pytest.mark.parametrize("throttle", [None, _ON_DECLINE])
def test_a_usage_limited_park_on_a_runner_set_to_hold_stays_parked(
    tmp_path: Path, throttle: ThrottleSettings | None
) -> None:
    store, hub, ctx = _parked_lease(tmp_path, throttle)

    _on_unpause(store, ctx)

    assert hub.releases == []
    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_an_operator_held_usage_limited_park_is_never_offered(tmp_path: Path) -> None:
    store, hub, ctx = _parked_lease(tmp_path, _ON_USAGE_LIMIT)
    hub.chunks["ch_1"] = dataclasses.replace(
        hub.chunks["ch_1"], pause=ChunkPause(by="operator", set_at=_NOW.isoformat())
    )

    _on_unpause(store, ctx)
    hub.chunks["ch_1"] = dataclasses.replace(hub.chunks["ch_1"], pause=None)
    _on_unpause(store, ctx, ask_parked=True)

    assert hub.releases == []
    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_a_usage_limited_park_whose_floor_opened_wakes_instead(tmp_path: Path) -> None:
    store, hub, ctx = _parked_lease(tmp_path, _ON_USAGE_LIMIT)
    assert isinstance(ctx.clock, FixedClock)
    ctx.clock.advance(timedelta(hours=3))

    _on_unpause(store, ctx)

    assert hub.releases == []
    assert store.pause_parked_lease_ids() == set()
    assert [lease.lease_id for lease in store.list_active_leases()] == ["lease_1"]
