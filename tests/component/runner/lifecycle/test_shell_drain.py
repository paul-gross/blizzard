"""Replay a submitted shell result only until its durable disposition."""

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import pytest

from tests.support.capture_recording import CommittedFacts, assert_buffered_under_the_lease_lock
from tests.support.declaration_seeds import lease_locked
from tests.support.runner_fakes import FakeHub, SqlAlchemyRunnerStore
from tests.support.scaffolding import capture_statements
from tests.support.shell_fixture import admit_shell, mint
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.check_report import Report
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.fact_kinds import EVENT_RECORDED, LEASE_MINTED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.hub.chunk_status_cache import MemoizingChunkViewCache
from winter_fleet.runner.hub.client import CompletionRefused, HubClientError
from winter_fleet.runner.hub.outbound import CompletionFacts
from winter_fleet.runner.hub.outbound_buffer import COMPLETION_KIND
from winter_fleet.runner.leases.model import Lease, NewLease, NewMint
from winter_fleet.runner.lifecycle import drain, shell_run
from winter_fleet.runner.lifecycle.advance import AdvanceSweep
from winter_fleet.runner.lifecycle.drain import DRAIN_LIMIT, OutboundDrain
from winter_fleet.runner.lifecycle.reap import ReapSweep
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion, CompletionArtifact


def submitted(hub: FakeHub) -> tuple[LoopContext, Lease]:
    ctx, lease = mint(hub)
    OutboundDrain(ctx).run()
    buffer_shell(ctx, lease)
    return ctx, lease


def buffer_shell(ctx: LoopContext, lease: Lease) -> None:
    report = '{"version":1,"outcome":"pass","summary":"No checks run","results":[]}'
    completion = Completion(
        choice="pass",
        epoch=lease.epoch,
        lease_id=lease.lease_id,
        route_token="token",
        from_node_id=lease.node_id,
        artifacts=[CompletionArtifact(kind=ArtifactKind.ASSET, name="check-report", content=report)],
    )
    with lease_locked(ctx.stores.transactions, lease.lease_id) as transaction:
        CompletionFacts(ctx).completion(lease, completion, at=ctx.clock.now(), transaction=transaction)
    assert ctx.stores.lease_record.shell_phase(lease.lease_id) == "submitted"


def test_lost_response_reuses_original_payload_and_does_not_retry_commands() -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    submit = hub.submit_completion
    hub.apply_responses = [ApplyReply(ApplyOutcome.PARKED_AT_GATE, detail="refused handoff")] * 2

    def lose_reply(chunk_id: str, completion: Completion) -> ApplyReply:
        submit(chunk_id, completion)
        raise HubClientError("connection lost")

    hub.submit_completion = lose_reply
    OutboundDrain(ctx).run()
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert ctx.stores.outbound.pending_submission_lease_ids() == {lease.lease_id}
    assert ctx.stores.lease_record.list_active_leases() == [lease]
    hub.submit_completion = submit
    OutboundDrain(ctx).run()
    assert len(hub.completions) == 2 and hub.completions[0] == hub.completions[1]
    assert hub.completions[1][1].lease_id == lease.lease_id
    assert ctx.stores.environments.bindings_for_chunk("ch")
    assert not ctx.stores.outbound.pending_submission_lease_ids()
    assert not ctx.stores.lease_record.list_active_leases()


def test_closed_before_ack_clears_without_resubmission(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    hub.apply_responses = [ApplyReply(ApplyOutcome.HUB_NODE_TAKEN, detail="hub landing")]

    def interrupt(seq: int, **kwargs: object) -> None:
        raise RuntimeError("crash before ack")

    with monkeypatch.context() as patch:
        patch.setattr(ctx.stores.outbound, "ack_outbound", interrupt)
        OutboundDrain(ctx).run()
    assert ctx.stores.outbound.pending_submission_lease_ids() == {lease.lease_id}
    assert ctx.stores.lease_record.shell_phase(lease.lease_id) == "closed"
    OutboundDrain(ctx).run()
    assert len(hub.completions) == 1
    assert not ctx.stores.outbound.pending_submission_lease_ids()
    assert ctx.stores.environments.bindings_for_chunk("ch")


@pytest.mark.parametrize("outcome", [ApplyOutcome.MIGRATED, ApplyOutcome.DONE])
def test_committed_release_frees_binding(outcome: ApplyOutcome) -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    hub.apply_responses = [ApplyReply(outcome, detail="released")]
    OutboundDrain(ctx).run()
    assert ctx.stores.lease_record.shell_phase(lease.lease_id) == "closed"
    assert not ctx.stores.environments.bindings_for_chunk("ch")


def refuse(chunk_id: str, completion: Completion) -> ApplyReply:
    raise CompletionRefused("HTTP 409")


def add_paused_shell(ctx: LoopContext, hub: FakeHub, key: str) -> None:
    at = ctx.clock.now()
    lease = NewLease(key, key, "graph", "node", "Checks", 1, 0, at)
    seq = ctx.stores.lease_record.record_mint(
        NewMint(lease, None, LEASE_MINTED, "{}", shell=True, shell_route_id="route")
    )
    admit_shell(ctx.stores.outbound, ctx.stores.lease_record, ctx.stores.transactions, seq, key, at=at)
    active = ctx.stores.lease_record.active_lease(key)
    assert active is not None
    buffer_shell(ctx, active)
    hub.chunks[key] = replace(hub.chunks["ch"], chunk_id=key, status=ChunkStatus.PAUSED)


def enqueue_event(ctx: LoopContext, chunk_id: str | None = None) -> int:
    return ctx.stores.outbound.enqueue_outbound(
        kind=EVENT_RECORDED, chunk_id=chunk_id, lease_id=None, payload="{}", created_at=ctx.clock.now()
    )


def test_full_paused_pages_pass_events_in_order_and_revisit_resumed_head(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drain, "DRAIN_LIMIT", 2)
    hub = FakeHub()
    ctx, lease = submitted(hub)
    running = hub.chunks["ch"]
    hub.chunks["ch"] = replace(running, status=ChunkStatus.PAUSED)

    add_paused_shell(ctx, hub, "second")
    first = enqueue_event(ctx)
    add_paused_shell(ctx, hub, "third")
    add_paused_shell(ctx, hub, "fourth")
    last = enqueue_event(ctx)
    hub.chunk_statuses_calls.clear()
    OutboundDrain(ctx).run()
    assert hub.chunk_statuses_calls == [["ch", "second"]]
    hub.chunks["ch"] = running
    hub.apply_responses = [ApplyReply(ApplyOutcome.DONE, detail="released")]
    for n in range(3):
        add_paused_shell(ctx, hub, f"new-{n}-a")
        add_paused_shell(ctx, hub, f"new-{n}-b")
        OutboundDrain(ctx).run()
    assert [fact.seq for fact in hub.pushed[-2:]] == [first, last]
    assert [completion.lease_id for _, completion in hub.completions] == [lease.lease_id]
    assert all(len(batch) <= 2 for batch in hub.chunk_statuses_calls)


def test_failed_discovery_batch_does_not_fan_out() -> None:
    hub = FakeHub()
    ctx, _ = submitted(hub)
    add_paused_shell(ctx, hub, "second")
    calls: list[list[str]] = []

    def outage(chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        calls.append(list(chunk_ids))
        raise HubClientError("offline")

    hub.down = True
    hub.chunk_statuses = outage
    OutboundDrain(replace(ctx, chunk_views=MemoizingChunkViewCache(hub))).run()
    assert calls == [["ch", "second"]]
    assert ctx.stores.outbound.pending_outbound_count() == 2


def test_payload_limit_stops_cursor_before_undelivered_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drain, "DRAIN_LIMIT", 2)
    hub = FakeHub()
    ctx, _ = submitted(hub)
    hub.chunks["ch"] = replace(hub.chunks["ch"], status=ChunkStatus.PAUSED)

    before = [enqueue_event(ctx) for _ in range(3)]
    add_paused_shell(ctx, hub, "second")
    after = enqueue_event(ctx)
    OutboundDrain(ctx).run()
    assert hub.push_facts_calls[-1] == before[:2]
    OutboundDrain(ctx).run()
    assert hub.push_facts_calls[-1] == [before[-1], after]
    assert ctx.stores.outbound.pending_outbound_count() == 2


@pytest.mark.parametrize("http_refusal", [True, False])
def test_pause_racing_submission_preserves_event_order_and_replays_on_resume(http_refusal: bool) -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    outbound = ctx.stores.outbound
    (original,) = outbound.pending_outbound()
    submit = hub.submit_completion
    running = hub.chunks["ch"]
    attempts: list[Completion] = []

    def pause_on_submit(chunk_id: str, completion: Completion) -> ApplyReply:
        attempts.append(completion)
        hub.chunks[chunk_id] = replace(running, status=ChunkStatus.PAUSED)
        if http_refusal:
            raise CompletionRefused("HTTP 409")
        return ApplyReply(ApplyOutcome.FAILURE, detail="paused")

    hub.submit_completion = pause_on_submit
    behind = enqueue_event(ctx, "ch")
    other = enqueue_event(ctx, "other")
    OutboundDrain(ctx).run()
    assert [fact.seq for fact in hub.pushed[-2:]] == [behind, other]
    assert outbound.pending_outbound() == [original]

    backlog = [enqueue_event(ctx, "ch") for _ in range(DRAIN_LIMIT - 2)]
    unrelated = [enqueue_event(ctx), enqueue_event(ctx, "another")]
    OutboundDrain(ctx).run()
    assert [fact.seq for fact in hub.pushed[-DRAIN_LIMIT:]] == backlog + unrelated
    assert outbound.pending_outbound() == [original]
    assert ctx.stores.lease_record.list_active_leases() == [lease]
    assert len(attempts) == 1

    hub.chunks["ch"] = running
    hub.submit_completion = submit
    hub.apply_responses = [ApplyReply(ApplyOutcome.DONE, detail="released")]
    OutboundDrain(ctx).run()
    OutboundDrain(ctx).run()
    assert hub.completions == [("ch", attempts[0])]
    assert not outbound.pending_submission_lease_ids()
    assert not ctx.stores.lease_record.list_active_leases()


def test_http_refusal_waits_for_fresh_ownership_then_unblocks_fifo() -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    hub.submit_completion = refuse
    ctx.chunk_views.get("ch")
    outbound = ctx.stores.outbound
    later = outbound.enqueue_outbound(
        kind=EVENT_RECORDED, chunk_id="other", lease_id=None, payload="{}", created_at=ctx.clock.now()
    )
    hub.down = True
    OutboundDrain(ctx).run()
    assert outbound.pending_submission_lease_ids() == {lease.lease_id}
    assert ctx.stores.lease_record.list_active_leases() == [lease]
    assert later not in [fact.seq for fact in hub.pushed]

    hub.down = False
    hub.chunks["ch"] = replace(hub.chunks["ch"], route_runner_id="other-runner", route_workspace_id="ws2")
    OutboundDrain(ctx).run()
    assert not outbound.pending_submission_lease_ids()
    assert not ctx.stores.lease_record.list_active_leases()
    assert not ctx.stores.environments.bindings_for_chunk("ch")
    assert later in [fact.seq for fact in hub.pushed]


@pytest.mark.parametrize("http_refusal", [True, False])
@pytest.mark.parametrize("superseded", [True, False])
def test_only_live_rejection_retries(superseded: bool, http_refusal: bool) -> None:
    hub = FakeHub()
    ctx, lease = submitted(hub)
    if superseded:
        hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=lease.epoch + 1)
    if http_refusal:
        hub.submit_completion = refuse
    else:
        hub.apply_responses = [ApplyReply(ApplyOutcome.FAILURE, detail="rejected")]
    OutboundDrain(ctx).run()
    records = ctx.stores.lease_record
    assert not ctx.stores.outbound.pending_submission_lease_ids()
    if superseded:
        assert records.closure_reason(lease.lease_id) == LeaseClosureReason.PREEMPTED
        assert not records.list_active_leases()
    else:
        assert records.closure_reason(lease.lease_id) == LeaseClosureReason.FAILED
        (retry,) = records.list_active_leases()
        assert retry.epoch > lease.epoch and records.shell_phase(retry.lease_id) == "waiting"


def test_the_shell_capture_buffers_under_the_lease_lock_and_announces_after_the_commit(tmp_path: Path) -> None:
    ctx, lease = mint(FakeHub(), url=f"sqlite:///{tmp_path / 'runner.db'}")
    OutboundDrain(ctx).run()
    facts = CommittedFacts(ctx.stores.outbound)
    store = ctx.stores.outbound
    assert isinstance(store, SqlAlchemyRunnerStore)
    report = Report(version=1, outcome="pass", summary="No checks run", results=())

    with capture_statements(store.engine) as statements:
        shell_run._submit(replace(ctx, events=facts.publisher), lease, "token", report)  # pyright: ignore[reportPrivateUsage]

    assert_buffered_under_the_lease_lock(statements, lease.lease_id)
    assert facts.announced == [(COMPLETION_KIND, True)]
