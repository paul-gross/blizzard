"""The isolated shell mint is a durable admission barrier before any plan read."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.child_launch import supervisor_for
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
from tests.support.scaffolding import count_queries
from tests.support.shell_fixture import admit_shell, mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import FactPushAck, HubClientError, PushedFact
from winter_fleet.runner.leases.closure import SHELL_QUARANTINED
from winter_fleet.runner.leases.model import Lease, NewLease, NewMint, ShellAttempt, ShellSupervisor
from winter_fleet.runner.lifecycle.advance import AdvanceSweep
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.binding_recovery import BindingRecoverySweep
from winter_fleet.runner.lifecycle.claim import InterruptedClaims
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.reap import ReapSweep
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs


def test_shell_journal_projects_routes_and_supervisors_in_one_batch() -> None:
    store = make_store("sqlite://")
    at = datetime(2026, 12, 12, tzinfo=UTC)
    expected: dict[str, ShellAttempt] = {}
    for n in range(8):
        key, route = f"lease_{n}", f"route_{n}"
        lease = NewLease(key, f"ch_{n}", "graph", "node", "Checks", 1, 0, at)
        seq = store.record_mint(NewMint(lease, None, LEASE_MINTED, "{}", shell=True, shell_route_id=route))
        admit_shell(store, store, store, seq, key, at=at)
        if n % 2:
            expected[key] = ShellAttempt("admitted", route, None)
        else:
            store.record_shell_running(
                key, supervisor_pid=100 + n, boot_id="boot", start_ticks=n, incarnation=f"proof-{n}", at=at
            )
            expected[key] = ShellAttempt("running", route, ShellSupervisor(100 + n, "boot", n, f"proof-{n}"))
    ids = list(expected)
    assert store.shell_attempts(ids) == expected
    one = count_queries(store.engine, lambda: store.shell_attempts(ids[:1]))
    assert count_queries(store.engine, lambda: store.shell_attempts(ids)) == one


def test_lost_admission_blocks_later_sequences_and_replays_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    records = ctx.stores.lease_record
    assert lease.session is lease.pid is lease.harness_id is lease.resolved_model is None
    outbound = ctx.stores.outbound
    seq = outbound.pending_outbound()[0].seq
    later = outbound.enqueue_outbound(
        kind="event.recorded", chunk_id="ch", lease_id=None, payload="{}", created_at=ctx.clock.now()
    )
    push = hub.push_facts
    plans: list[str] = []

    def observe_plan(ctx: object, lease: Lease, journal: object) -> None:
        plans.append(lease.lease_id)

    monkeypatch.setattr("winter_fleet.runner.lifecycle.advance.advance_shell", observe_plan)

    def lose_response(facts: Sequence[PushedFact]) -> FactPushAck:
        push(facts)
        raise HubClientError("lost reply")

    hub.push_facts = lose_response
    OutboundDrain(ctx).run()
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert not plans
    assert records.shell_phase(lease.lease_id) == "waiting"
    assert [row.seq for row in outbound.pending_outbound()] == [seq, later]
    hub.push_facts = push
    OutboundDrain(ctx).run()
    assert hub.push_facts_calls == [[seq], [seq], [later]]
    assert records.shell_phase(lease.lease_id) == "admitted"
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert plans == [lease.lease_id]


@pytest.mark.parametrize("ended", [False, True])
def test_rejection_is_consumed_once_and_only_live_denials_spend_retry(ended: bool) -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)

    def deny(facts: Sequence[PushedFact]) -> FactPushAck:
        seqs = [fact.seq for fact in facts]
        return FactPushAck(0, [], [], seqs, seqs if ended else [])

    hub.push_facts = deny
    records = ctx.stores.lease_record
    OutboundDrain(ctx).run()
    if ended:
        hub.chunks["ch"] = replace(hub.chunks["ch"], route_id=None, route_runner_id=None, status=ChunkStatus.READY)
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.shell_phase(lease.lease_id) == "closed"
    new = records.active_lease_for_chunk("ch")
    if ended:
        assert new is None
        assert records.attempt_count("ch", "node") == 0
        assert records.closure_reason(lease.lease_id) == LeaseClosureReason.RELEASED
        return
    assert new is not None and new.epoch == lease.epoch + 1 and new.session is None
    assert records.shell_phase(new.lease_id) == "waiting"
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.FAILED
    OutboundDrain(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.closure_reason(new.lease_id) == LeaseClosureReason.ESCALATED
    assert records.active_lease_for_chunk("ch") is None
    assert records.attempt_count("ch", "node") == 2


def test_recovery_waits_for_the_original_supervisor_to_exit_before_retrying(tmp_path: Path) -> None:
    ctx, lease = mint(FakeHub())
    ctx = replace(ctx, worker_scratch=WorkerScratchDirs(str(tmp_path)))
    OutboundDrain(ctx).run()
    records = ctx.stores.lease_record
    held = ctx.stores.environments.identified_held_bindings("ch")
    receipt = Path(ctx.worker_scratch.ensure(lease.lease_id)) / "shell-clean-current"
    with supervisor_for(receipt) as supervisor:
        records.record_shell_running(
            lease.lease_id,
            supervisor_pid=supervisor.pid,
            boot_id=supervisor.boot_id,
            start_ticks=supervisor.start_ticks,
            incarnation="current",
            at=ctx.clock.now(),
        )
        supervisor.start()
        for finished in (False, True):
            if finished:
                supervisor.finish()  # Even a valid receipt cannot supersede the live supervisor.
            ReapSweep(ctx).run()
            AdvanceSweep(ctx).run()
            assert records.list_active_leases() == [lease]
            assert records.shell_phase(lease.lease_id) == "running"
            assert ctx.stores.binding_recovery.quarantined_chunks() == set()
            assert ctx.stores.environments.identified_held_bindings("ch") == held

    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.REAPED
    (retry,) = records.list_active_leases()
    assert retry.epoch == lease.epoch + 1 and records.shell_phase(retry.lease_id) == "waiting"
    assert ctx.stores.binding_recovery.quarantined_chunks() == set()
    assert ctx.stores.environments.identified_held_bindings("ch") == held


def test_dead_supervisor_without_receipt_quarantines_even_with_retries_left(tmp_path: Path) -> None:
    ctx, lease = mint(FakeHub())
    ctx = replace(ctx, worker_scratch=WorkerScratchDirs(str(tmp_path)))
    scratch = Path(ctx.worker_scratch.ensure(lease.lease_id))
    (scratch / "shell-clean").write_bytes(b"clean\n")
    (scratch / "shell-clean-previous").write_bytes(b"clean\n")
    OutboundDrain(ctx).run()
    records = ctx.stores.lease_record
    records.record_shell_running(
        lease.lease_id,
        supervisor_pid=1,
        boot_id="previous-boot",
        start_ticks=1,
        incarnation="current",
        at=ctx.clock.now(),
    )
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.closure_reason(lease.lease_id) == SHELL_QUARANTINED
    assert ctx.stores.binding_recovery.quarantined_chunks() == {"ch"}
    assert ctx.stores.environments.bindings_for_chunk("ch")
    assert records.active_lease_for_chunk("ch") is None


def test_dead_supervisor_with_cleanup_receipt_retries_on_held_binding(tmp_path: Path) -> None:
    ctx, lease = mint(FakeHub())
    ctx = replace(ctx, worker_scratch=WorkerScratchDirs(str(tmp_path)))
    OutboundDrain(ctx).run()
    records = ctx.stores.lease_record
    records.record_shell_running(
        lease.lease_id,
        supervisor_pid=1,
        boot_id="previous-boot",
        start_ticks=1,
        incarnation="current",
        at=ctx.clock.now(),
    )
    held = ctx.stores.environments.identified_held_bindings("ch")
    receipt = Path(ctx.worker_scratch.ensure(lease.lease_id)) / "shell-clean-current"
    receipt.write_bytes(b"clean\n")
    ReapSweep(ctx).run()
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.REAPED
    (retry,) = records.list_active_leases()
    assert records.shell_phase(retry.lease_id) == "waiting" and retry.epoch == lease.epoch + 1
    assert ctx.stores.environments.identified_held_bindings("ch") == held


@pytest.mark.parametrize("crash", [False, True])
def test_denied_retry_survives_a_gap_before_remint(monkeypatch: pytest.MonkeyPatch, crash: bool) -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=lease.epoch - 1)
    records = ctx.stores.lease_record

    def deny(facts: Sequence[PushedFact]) -> FactPushAck:
        return FactPushAck(0, [], [], [facts[0].seq], [])

    def unavailable(chunk_id: str) -> Envelope:
        raise HubClientError("temporarily unavailable")

    def interrupted(self: Attempt) -> None:
        raise RuntimeError("crash after close")

    hub.push_facts = deny
    OutboundDrain(ctx).run()
    with monkeypatch.context() as patch:
        if crash:
            patch.setattr(Attempt, "requeue", interrupted)
            with pytest.raises(RuntimeError, match="crash after close"):
                AdvanceSweep(ctx).run()
        else:
            patch.setattr(hub, "get_envelope", unavailable)
            AdvanceSweep(ctx).run()
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.FAILED
    assert records.list_active_leases() == []
    InterruptedClaims(ctx).reconcile()
    assert records.list_active_leases() == []  # hub still reports the lower epoch
    AdvanceSweep(ctx).run()
    AdvanceSweep(ctx).run()
    (retry,) = records.list_active_leases()
    assert retry.epoch == lease.epoch + 1 and retry.session is retry.harness_id is None
    assert records.shell_phase(retry.lease_id) == "waiting"
    assert records.attempt_count("ch", "node") == 2
    OutboundDrain(ctx).run()
    AdvanceSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.closure_reason(retry.lease_id) == LeaseClosureReason.ESCALATED
    assert not records.list_active_leases()


def test_denied_while_paused_waits_for_unpause_then_retries_once() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    records = ctx.stores.lease_record
    hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=0, status=ChunkStatus.PAUSED)

    def deny(facts: Sequence[PushedFact]) -> FactPushAck:
        return FactPushAck(0, [], [], [facts[0].seq], [])

    hub.push_facts = deny
    OutboundDrain(ctx).run()
    Attempt(ctx, lease).reject_shell(via="shell mint denied")
    AdvanceSweep(ctx).run()
    assert records.shell_phase(lease.lease_id) == "denied"
    assert not hub.get_envelope_calls
    hub.chunks["ch"] = replace(hub.chunks["ch"], status=ChunkStatus.RUNNING)
    ctx.chunk_views.invalidate("ch")
    ReapSweep(ctx).run()
    AdvanceSweep(ctx).run()
    AdvanceSweep(ctx).run()
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.FAILED
    (retry,) = records.list_active_leases()
    assert retry.epoch == lease.epoch + 1 and records.shell_phase(retry.lease_id) == "waiting"
    assert hub.get_envelope_calls == ["ch"]


def test_immediate_rejection_cannot_spend_a_retry_on_a_replacement_route() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    records = ctx.stores.lease_record
    hub.chunks["ch"] = replace(hub.chunks["ch"], route_id="replacement")

    def deny(facts: Sequence[PushedFact]) -> FactPushAck:
        return FactPushAck(0, [], [], [facts[0].seq], [])

    hub.push_facts = deny
    OutboundDrain(ctx).run()
    AdvanceSweep(ctx).run()
    InterruptedClaims(ctx).reconcile()
    assert records.closure_reason(lease.lease_id) == LeaseClosureReason.PREEMPTED
    assert records.attempt_count("ch", "node") == 0
    assert not records.list_active_leases() and not hub.get_envelope_calls


@pytest.mark.parametrize("epoch", [0, 1])
def test_retry_cannot_cross_a_replaced_route_even_on_the_same_runner(epoch: int) -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    Attempt(ctx, lease).close(LeaseClosureReason.FAILED, ctx.clock.now())
    hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=epoch, route_id="replacement")
    ctx.chunk_views.invalidate("ch")
    Attempt(ctx, lease).requeue()
    InterruptedClaims(ctx).reconcile()
    AdvanceSweep(ctx).run()
    assert not ctx.stores.lease_record.list_active_leases()
    assert not hub.get_envelope_calls


def test_incomplete_binding_cannot_be_released_and_claimed_clean() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    hub.chunks["ch"] = replace(hub.chunks["ch"], route_environment_ids=["e1", "missing"])
    BindingRecoverySweep(ctx).run()
    assert ctx.stores.lease_record.closure_reason(lease.lease_id) == SHELL_QUARANTINED
    assert ctx.stores.environments.bindings_for_chunk("ch")


@pytest.mark.parametrize("missing", ["workspace", "environments"])
def test_leaseless_interrupted_claim_holds_binding_when_route_identity_is_missing(missing: str) -> None:
    store = make_store("sqlite://")
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None)
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=harness,
    )
    store.record_binding(
        chunk_id="ch",
        environment_id="e1",
        workdir="/ws/e1",
        bound_at=ctx.clock.now(),
        workspace_id="ws1",
        project_id="project",
    )
    hub.chunks["ch"] = ChunkState(
        "ch",
        ChunkStatus.RUNNING,
        FIXTURE_RUNNER_ID,
        "route",
        None if missing == "environments" else ["e1"],
        None if missing == "workspace" else "ws1",
        latest_epoch=1,
        project_id="project",
    )
    hub.envelopes["ch"] = make_envelope("ch", "check", node_id="node", choices=[])
    held = store.bindings_for_chunk("ch")
    assert len(held) == 1

    InterruptedClaims(ctx).reconcile()

    assert store.bindings_for_chunk("ch") == held
    assert not store.list_active_leases()
    assert not harness.spawns
    assert not harness.resumed
    assert not hub.releases
    assert not provider.released
