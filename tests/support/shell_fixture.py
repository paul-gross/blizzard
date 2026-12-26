"""Sessionless shell visit over real runner repositories and a scriptable hub."""

import json
from dataclasses import replace
from datetime import datetime
from typing import Any

from tests.support.declaration_seeds import lease_locked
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
from winter_fleet.foundation.fact_kinds import EVENT_RECORDED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.outbound_buffer import IWriteOutboundRepository
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.record import IWriteLeaseRecordRepository
from winter_fleet.runner.lifecycle.shell_run import advance_shell
from winter_fleet.runner.lifecycle.spawn import Environments, Spawner
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.transactions import IRunnerTransactions


def mint(
    hub: FakeHub, *, retries: int = 1, url: str = "sqlite://", environment: str = "e1"
) -> tuple[LoopContext, Lease]:
    store = make_store(url)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({environment: "/ws/e1"}),
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None),
    )
    store.record_binding(
        chunk_id="ch",
        environment_id=environment,
        workdir="/ws/e1",
        bound_at=ctx.clock.now(),
        workspace_id="ws1",
        project_id="project",
    )
    store.set_route_token("ch", token="token", at=ctx.clock.now())
    hub.chunks["ch"] = ChunkState(
        "ch",
        ChunkStatus.RUNNING,
        FIXTURE_RUNNER_ID,
        "route",
        [environment],
        "ws1",
        latest_epoch=1,
        project_id="project",
    )
    env = make_envelope("ch", "check", node_id="node", choices=[], retries_max=retries)
    hub.envelopes["ch"] = replace(env, node=replace(env.node, mode="shell"))
    Spawner(ctx).enter_node(
        "ch", hub.envelopes["ch"], Environments(store.bindings_for_chunk("ch")).acquired, via="test"
    )
    lease = store.active_lease_for_chunk("ch")
    assert lease is not None
    return ctx, lease


def admit_shell(
    outbound: IWriteOutboundRepository,
    lease_record: IWriteLeaseRecordRepository,
    units: IRunnerTransactions,
    seq: int,
    lease_id: str,
    *,
    at: datetime,
) -> None:
    """The hub's admission of a shell mint, as the drain records it: the ack and its disposition in one unit."""
    with lease_locked(units, lease_id) as unit:
        if outbound.ack_shell_mint(seq, lease_id, acked_at=at, transaction=unit):
            lease_record.record_shell_disposition(lease_id, disposition="admitted", at=at, transaction=unit)


def failed_shell_event(environment: str, *, retries: int) -> dict[str, Any]:
    """The event a runner reports for a shell step it fails because ``environment``'s workspace is no longer
    declared, as its outbound buffer holds it: retried while ``retries`` remain, else lost."""
    hub = FakeHub()
    ctx, lease = mint(hub, retries=retries, environment=environment)
    now = ctx.clock.now()
    ctx.stores.environments.record_release(chunk_id="ch", environment_id=environment, released_at=now)
    ctx.stores.environments.record_binding(
        chunk_id="ch",
        environment_id=environment,
        workdir="/ws/e1",
        bound_at=now,
        workspace_id="undeclared",
        project_id="project",
    )
    hub.chunks["ch"] = replace(hub.chunks["ch"], route_workspace_id="undeclared")
    minted = ctx.stores.outbound.pending_outbound()[-1]
    admit_shell(
        ctx.stores.outbound, ctx.stores.lease_record, ctx.stores.transactions, minted.seq, lease.lease_id, at=now
    )
    advance_shell(ctx, lease, ctx.stores.lease_record.shell_attempts([lease.lease_id])[lease.lease_id])
    [event] = [
        json.loads(fact.payload) for fact in ctx.stores.outbound.pending_outbound() if fact.kind == EVENT_RECORDED
    ]
    return event
