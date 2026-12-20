"""The startup recovery sweep for stale and unspawned leases."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository, pending_recovery_chunks
from winter_fleet.runner.hub.chunk_status_cache import MissingChunkCursor
from winter_fleet.runner.leases.activity import Liveness
from winter_fleet.runner.leases.asks import IWriteAskRepository
from winter_fleet.runner.leases.liveness import IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.record import IWriteLeaseRecordRepository
from winter_fleet.runner.lifecycle.attempt import Attempt, AttemptContext
from winter_fleet.runner.lifecycle.binding_recovery import mismatched_active_chunks
from winter_fleet.runner.lifecycle.model import ReapMove, TakeoverHolds, reap_move
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.shell_recovery import recovery_owns
from winter_fleet.runner.lifecycle.spawn import SpawnConfig, Spawner, SpawnStores
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository

_log = get_logger("winter_fleet.runner.loop")

_CP_REAP_BEFORE = crashpoint("reap.before-expire", "entered REAP; no lease expired yet")
_CP_REAP_AFTER = crashpoint("reap.after-expire", "REAP done; stale leases expired")


class ReapStores(SpawnStores, Protocol):
    @property
    def binding_recovery(self) -> IReadBindingRecoveryRepository: ...
    @property
    def asks(self) -> IWriteAskRepository: ...
    @property
    def takeover(self) -> IReadTakeoverRepository: ...
    @property
    def lease_record(self) -> IWriteLeaseRecordRepository: ...
    @property
    def liveness(self) -> IWriteLeaseLivenessRepository: ...


class ReapConfig(SpawnConfig, Protocol):
    @property
    def hung_after_seconds(self) -> int: ...


class ReapContext(AttemptContext, Protocol):
    @property
    def missing_chunk_cursor(self) -> MissingChunkCursor: ...
    @property
    def stores(self) -> ReapStores: ...
    @property
    def config(self) -> ReapConfig: ...


@dataclass(frozen=True)
class ReapSweep:
    ctx: ReapContext

    def run(self) -> None:
        """Expire unspawned, stalled, or over-limit leases after registration."""
        ctx = self.ctx
        if registered_runner_id(ctx.identity) is None:
            # Failing an attempt judges whether its route is still ours — not knowable before the
            # first registration, so every reap waits for it.
            _log.info("reap deferred — not registered at the hub yet", runner_name=ctx.config.runner_name)
            return
        _CP_REAP_BEFORE.reached()
        braked = not Spawner(ctx).brakes().starts_processes
        now = ctx.clock.now()
        parked = ctx.stores.asks.parked_lease_ids()
        takeovers = TakeoverHolds.of(ctx.stores.takeover.open_takeovers())
        active_leases = ctx.stores.lease_record.list_active_leases()
        shells = ctx.stores.lease_record.shell_attempts([lease.lease_id for lease in active_leases])
        pending = ctx.stores.outbound.pending_submission_lease_ids()
        recovering = pending_recovery_chunks(ctx.stores.binding_recovery)
        recovering |= mismatched_active_chunks(ctx)
        # One bulk read for every candidate's heartbeat/spawn/evidence (`bzh:bulk-reconstitution`).
        liveness_facts = ctx.stores.liveness.liveness_facts(
            [lease.lease_id for lease in active_leases if lease.lease_id not in shells]
        )
        hung_after = timedelta(seconds=ctx.config.hung_after_seconds)
        deferred = 0
        for lease in active_leases:
            if lease.chunk_id in recovering:
                continue
            journal = shells.get(lease.lease_id)
            phase = journal.phase if journal else None
            facts = liveness_facts.get(lease.lease_id)
            move = reap_move(
                lease,
                taken_over=takeovers.holds_lease(lease),
                parked=lease.lease_id in parked,
                shell_phase=phase,
                pending_submission=lease.lease_id in pending,
                alive=phase is None
                and lease.pid is not None
                and ctx.process.is_alive(lease.pid, lease.process_start_time or ""),
                stale=phase is None and Liveness.of_facts(lease, facts).stale(now, threshold=hung_after),
                braked=braked,
                over_limit=lease.over_time_limit(now),
            )
            if move is ReapMove.SHELL_RECOVERY:
                recovery_owns(ctx, lease, shells[lease.lease_id], retry=True)
            elif move is ReapMove.REAP_UNSPAWNED:
                if lease.pid is not None:
                    # A durably-provisional generation: close it unidentified before
                    # failing the attempt, so REAP doesn't leave the generation ambiguously open.
                    ctx.stores.liveness.record_identity_failed(lease.lease_id, at=now)
                _log.info("reaping unspawned lease", lease_id=lease.lease_id, chunk_id=lease.chunk_id)
                Attempt(ctx, lease, braked, journal=journal).fail(reason=LeaseClosureReason.REAPED, via="reap")
            elif move is ReapMove.DEFER:
                deferred += 1
            elif move is ReapMove.REAP_OVER_LIMIT:
                _log.info("reaping worker past its time limit", lease_id=lease.lease_id, chunk_id=lease.chunk_id)
                Attempt(ctx, lease, braked, journal=journal).fail(
                    reason=LeaseClosureReason.REAPED,
                    via="time limit",
                    detail=f"time limit {lease.time_limit_seconds} s",
                )
            elif move is ReapMove.REAP_STALLED:
                _log.info("reaping stalled worker", lease_id=lease.lease_id, chunk_id=lease.chunk_id, pid=lease.pid)
                Attempt(ctx, lease, braked, journal=journal).fail(reason=LeaseClosureReason.REAPED, via="reap")
        if deferred:
            _log.info("reap deferred — locally paused", runner_name=ctx.config.runner_name, count=deferred)
        _CP_REAP_AFTER.reached()
