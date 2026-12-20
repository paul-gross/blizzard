"""Record a spawn or a closure the way the domain composes one: the lease write and its transcript segment change, in one
lease-locked unit opened and committed for the call."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_stores
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.stores import RunnerStores
from winter_fleet.runner.transactions import RunnerTransaction


def record_spawn_in_unit(
    stores: RunnerStores | SqlAlchemyRunnerStore,
    lease_id: str,
    *,
    session: SessionReference,
    spawned_at: datetime,
    spawn_cwd: str | None = None,
    **fields: Any,
) -> str:
    """``record_spawn`` and the generation's segment, in one unit; answers the segment's id."""
    bundle = _bundle(stores)
    lease = _lease(bundle, lease_id)
    with bundle.transactions.begin() as unit:
        transaction = unit.lock_set(leases=[lease_id])
        generation = bundle.liveness.record_spawn(
            lease_id, session=session, spawned_at=spawned_at, transaction=transaction, **fields
        )
        return _open_segment(bundle, lease, session, generation, spawned_at, spawn_cwd, transaction)


def record_identified_spawn_in_unit(
    stores: RunnerStores | SqlAlchemyRunnerStore,
    lease_id: str,
    *,
    session: SessionReference,
    identified_at: datetime,
    spawn_cwd: str | None = None,
    **fields: Any,
) -> str:
    """``record_identified_spawn`` and the generation's segment, in one unit; answers the segment's id."""
    bundle = _bundle(stores)
    lease = _lease(bundle, lease_id)
    with bundle.transactions.begin() as unit:
        transaction = unit.lock_set(leases=[lease_id])
        generation = bundle.liveness.record_identified_spawn(
            lease_id, session=session, identified_at=identified_at, transaction=transaction, **fields
        )
        return _open_segment(bundle, lease, session, generation, identified_at, spawn_cwd, transaction)


def _bundle(stores: RunnerStores | SqlAlchemyRunnerStore) -> RunnerStores:
    return make_stores(stores) if isinstance(stores, SqlAlchemyRunnerStore) else stores


def _lease(stores: RunnerStores, lease_id: str) -> Lease:
    lease = stores.lease_record.lease(lease_id)
    assert lease is not None
    return lease


def _open_segment(
    stores: RunnerStores,
    lease: Lease,
    session: SessionReference,
    generation: int,
    at: datetime,
    spawn_cwd: str | None,
    transaction: RunnerTransaction,
) -> str:
    return stores.transcript_ledger.open_transcript_segment(
        chunk_id=lease.chunk_id,
        node_id=lease.node_id,
        epoch=lease.epoch,
        generation=generation,
        lease_id=lease.lease_id,
        stamped_at=at,
        session=session,
        spawn_cwd=spawn_cwd,
        continues_session=True,
        model=lease.resolved_model,
        effort=lease.resolved_effort,
        transaction=transaction,
    )


def record_closure_in_unit(stores: RunnerStores | SqlAlchemyRunnerStore, **fields: Any) -> list[int]:
    """``record_closure`` and the finalizing of the lease's open segments, in one unit, as a closure composes them."""
    bundle = _bundle(stores)
    lease_id: str = fields["lease_id"]
    with bundle.transactions.begin() as unit:
        transaction = unit.lock_set(leases=[lease_id])
        seqs = bundle.lease_record.record_closure(transaction=transaction, **fields)
        ledger = bundle.transcript_ledger
        for segment in ledger.open_transcript_segments_for_lease(lease_id, transaction=transaction):
            ledger.finalize_transcript_segment(
                segment.segment_id, finalized_at=fields["closed_at"], transaction=transaction
            )
    return seqs
