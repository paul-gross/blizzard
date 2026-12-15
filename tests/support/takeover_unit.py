"""Record a takeover, ask, requeue, local pause or binding intent the way a test seeds one: inside a unit over the
adapter's own connections that locks its bound runner's key, opened and committed for the call."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, Protocol, cast

from blizzard.runner.auth.tokens import IWriteTokenRepository
from blizzard.runner.environments.recovery import BindingRecovery, BindingRelease, IWriteBindingRecoveryRepository
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository
from blizzard.runner.leases.asks import IReadAskRepository, IWriteAskRepository
from blizzard.runner.leases.operator_requests import IWriteRequeueRepository
from blizzard.runner.leases.record import IReadLeaseRecordRepository
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository, TakeoverHeldReads
from blizzard.runner.throttle.pause import IWritePauseRepository
from blizzard.runner.transactions import LockedRunnerTransaction, runner_lock
from tests.support.runner_units import bound_runner_id, locked_unit


@contextmanager
def connection_for_runner(adapter: object) -> Generator[LockedRunnerTransaction]:
    """A unit over ``adapter``'s connections locking the key of the runner they are bound to, committed when the
    block exits cleanly."""
    with locked_unit(adapter, runner_lock(bound_runner_id(adapter))) as transaction:
        yield transaction


def record_takeover_in_unit(
    store: IWriteTakeoverRepository, *, lease_token_hash: str | None = None, **fields: Any
) -> int | None:
    """``store.record_takeover(**fields)`` on a fresh runner-locked unit, committed when the call returns — with the
    reference lease's re-minted ``lease_token_hash``, when given, written first on the same unit through ``store``'s
    token half, as an open composes it."""
    with connection_for_runner(store) as transaction:
        if lease_token_hash is not None:
            tokens = cast(IWriteTokenRepository, store)
            tokens.record_lease_token(
                fields["lease_id"], lease_token_hash, fields["opened_at"], transaction=transaction
            )
        return store.record_takeover(transaction=transaction, **fields)


def record_ask_in_unit(asks: IWriteAskRepository, **fields: Any) -> None:
    """``asks.record_ask(**fields)`` on a fresh runner-locked unit, committed when the call returns."""
    with connection_for_runner(asks) as transaction:
        asks.record_ask(transaction=transaction, **fields)


def record_requeue_in_unit(requeues: IWriteRequeueRepository, **fields: Any) -> None:
    """``requeues.record_requeue(**fields)`` on a fresh runner-locked unit, committed when the call returns."""
    with connection_for_runner(requeues) as transaction:
        requeues.record_requeue(transaction=transaction, **fields)


def record_local_pause_in_unit(pause: IWritePauseRepository, **fields: Any) -> int:
    """``pause.record_local_pause(**fields)`` on a fresh runner-locked unit, committed when the call returns."""
    with connection_for_runner(pause) as transaction:
        return pause.record_local_pause(transaction=transaction, **fields)


def record_binding_recovery_in_unit(
    store: IWriteBindingRecoveryRepository, recovery: BindingRecovery, **fields: Any
) -> None:
    """``store.record_binding_recovery(recovery, **fields)`` on a fresh runner-locked unit."""
    with connection_for_runner(store) as transaction:
        store.record_binding_recovery(recovery, transaction=transaction, **fields)


def record_binding_release_in_unit(
    store: IWriteBindingRecoveryRepository, release: BindingRelease, **fields: Any
) -> bool:
    """``store.record_binding_release(release, **fields)`` on a fresh runner-locked unit."""
    with connection_for_runner(store) as transaction:
        return store.record_binding_release(release, transaction=transaction, **fields)


class IHeldReadsStore(
    IReadLeaseRecordRepository, IReadAskRepository, IReadOutboundRepository, IWriteTokenRepository, Protocol
):
    """A store answering every read a takeover open makes under the runner's lock, and its token write."""


def held_reads(store: IHeldReadsStore) -> TakeoverHeldReads:
    """The takeover open's locked reads and token write, all answered by ``store``."""
    return TakeoverHeldReads(leases=store, asks=store, outbound=store, tokens=store)
