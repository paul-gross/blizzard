"""A shell attempt's journal rows commit in the unit of the outbound write they ride beside: the mint's disposition
with its ack, and ``submitted`` with the completion's outbound row."""

from collections.abc import Callable, Sequence

import pytest

from blizzard.foundation.fact_kinds import LEASE_MINTED
from blizzard.foundation.store.unit_errors import TransactionMisuse
from blizzard.runner.hub.client import FactPushAck, PushedFact
from blizzard.runner.hub.outbound import CompletionFacts
from blizzard.runner.leases.model import Lease, NewLease, NewMint
from blizzard.runner.lifecycle.drain import OutboundDrain
from blizzard.runner.loop.context import LoopContext
from blizzard.runner.node_steps.submissions import Completion
from blizzard.runner.store.schema import shell_attempt_events
from tests.support.declaration_seeds import lease_locked
from tests.support.runner_fakes import FakeHub, SqlAlchemyRunnerStore
from tests.support.shell_fixture import mint


class _Interrupted(Exception):
    pass


def _journal(hub: FakeHub, lease_id: str) -> set[str]:
    store = hub.binding_store
    assert isinstance(store, SqlAlchemyRunnerStore)
    events = shell_attempt_events
    st = store.connections
    return {str(row.kind) for row in st.all(st.select(events, events.c.kind).where(events.c.lease_id == lease_id))}


def _mint_pending(ctx: LoopContext) -> bool:
    return any(e.acked_at is None and e.kind == LEASE_MINTED for e in ctx.stores.outbound.recent_outbound(10))


def _completion(lease: Lease) -> Completion:
    return Completion(choice="pass", epoch=lease.epoch, lease_id=lease.lease_id, from_node_id=lease.node_id)


def test_the_drain_records_the_mint_disposition_with_its_ack() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    OutboundDrain(ctx).run()
    assert not _mint_pending(ctx)
    assert _journal(hub, lease.lease_id) == {"waiting", "admitted"}


def test_an_ack_that_moves_no_row_records_no_disposition() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    push = hub.push_facts

    def acked_meanwhile(facts: Sequence[PushedFact]) -> FactPushAck:
        for fact in facts:
            ctx.stores.outbound.ack_outbound(fact.seq, acked_at=ctx.clock.now())
        return push(facts)

    hub.push_facts = acked_meanwhile
    OutboundDrain(ctx).run()
    assert _journal(hub, lease.lease_id) == {"waiting"}


def test_a_disposition_that_raises_rolls_back_its_ack(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    record: Callable[..., None] = ctx.stores.lease_record.record_shell_disposition

    def interrupted(*args: object, **kwargs: object) -> None:
        record(*args, **kwargs)
        raise _Interrupted

    monkeypatch.setattr(ctx.stores.lease_record, "record_shell_disposition", interrupted)
    OutboundDrain(ctx).run()  # the drain logs a failed delivery and continues the tick
    assert _mint_pending(ctx)
    assert _journal(hub, lease.lease_id) == {"waiting"}


def test_a_completion_marks_a_waiting_attempt_submitted_beside_its_row() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    CompletionFacts(ctx).completion(lease, _completion(lease), at=ctx.clock.now())
    assert ctx.stores.outbound.submission_buffered(lease.lease_id)
    assert _journal(hub, lease.lease_id) == {"waiting", "submitted"}


def test_a_completion_marks_no_attempt_that_is_not_waiting() -> None:
    hub = FakeHub()
    ctx, shell = mint(hub)
    new = NewLease("lease_agent", "ch_agent", shell.graph_id, shell.node_id, "Build", 1, 0, ctx.clock.now())
    ctx.stores.lease_record.record_mint(NewMint(new, None, LEASE_MINTED, "{}"))
    lease = ctx.stores.lease_record.active_lease(new.lease_id)
    assert lease is not None
    CompletionFacts(ctx).completion(lease, _completion(lease), at=ctx.clock.now())
    assert ctx.stores.outbound.submission_buffered(lease.lease_id)
    assert _journal(hub, lease.lease_id) == set()


def test_a_completion_unit_that_raises_rolls_back_both_rows() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    with pytest.raises(_Interrupted), lease_locked(ctx.stores.transactions, lease.lease_id) as transaction:
        CompletionFacts(ctx).completion(lease, _completion(lease), at=ctx.clock.now(), transaction=transaction)
        raise _Interrupted
    assert not ctx.stores.outbound.submission_buffered(lease.lease_id)
    assert _journal(hub, lease.lease_id) == {"waiting"}


def test_the_mint_disposition_writes_refuse_a_unit_that_does_not_lock_the_lease() -> None:
    hub = FakeHub()
    ctx, lease = mint(hub)
    [fact] = [e for e in ctx.stores.outbound.pending_outbound() if e.kind == LEASE_MINTED]
    now = ctx.clock.now()
    with pytest.raises(TransactionMisuse), ctx.stores.transactions.begin() as unit:
        ctx.stores.outbound.ack_shell_mint(fact.seq, lease.lease_id, acked_at=now, transaction=unit)
    with pytest.raises(TransactionMisuse), ctx.stores.transactions.begin() as unit:
        ctx.stores.lease_record.record_shell_disposition(
            lease.lease_id, disposition="admitted", at=now, transaction=unit
        )
