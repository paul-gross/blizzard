"""The Resume dispatch: re-attach to in-flight sessions a restart marked for same-lease resume."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository, pending_recovery_chunks
from winter_fleet.runner.hub.chunk_status_cache import MissingChunkCursor
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.binding_recovery import mismatched_active_chunks
from winter_fleet.runner.lifecycle.dormant import DormantContext, DormantSession, DormantStores
from winter_fleet.runner.lifecycle.model import Fenced, TakeoverHolds
from winter_fleet.runner.lifecycle.registration import registered_runner_id

# RESUME — the restart re-attach. Its un-recordable middle (a resume whose pid is not yet
# durable) is SPAWN's same by-construction gap; recovery re-runs RESUME idempotently.
_CP_RESUME_BEFORE = crashpoint("resume.before-reattach", "entered RESUME with marked intents; none re-attached yet")


class RestartResumeStores(DormantStores, Protocol):
    @property
    def binding_recovery(self) -> IReadBindingRecoveryRepository: ...


class RestartResumeContext(DormantContext, Protocol):
    """What the Resume dispatch reads: a dormant session's context."""

    @property
    def missing_chunk_cursor(self) -> MissingChunkCursor: ...
    @property
    def stores(self) -> RestartResumeStores: ...


@dataclass(frozen=True)
class RestartResume:
    ctx: RestartResumeContext

    def run(self) -> None:
        """Re-attach to in-flight sessions a restart marked for same-lease resume — startup recovery.

        Each marked lease is either resumed in place — unchanged ``lease_id``/``epoch``/
        ``session_id``, no retry consumed — or abandoned with no epoch bump. Runs before ADVANCE so a
        resumed lease reads live again by the time ADVANCE iterates."""
        ctx = self.ctx
        intents = ctx.stores.resume_intent.resume_intent_lease_ids()
        if not intents:
            return
        if registered_runner_id(ctx.identity) is None:
            return  # whether each route is still ours waits for the first registration; the intents are durable
        _CP_RESUME_BEFORE.reached()  # marked intents present; a crash here re-runs RESUME unchanged
        active = {lease.lease_id: lease for lease in ctx.stores.lease_record.list_active_leases()}
        recovering = pending_recovery_chunks(ctx.stores.binding_recovery)
        recovering |= mismatched_active_chunks(ctx)
        takeovers = TakeoverHolds.of(ctx.stores.takeover.open_takeovers())
        for lease_id in intents:
            lease = active.get(lease_id)
            if lease is None:
                ctx.stores.resume_intent.record_resume_clear(lease_id=lease_id, cleared_at=ctx.clock.now())
                continue
            if lease.chunk_id in recovering:
                continue
            if takeovers.holds_lease(lease):
                continue  # a person holds this session — the intent waits for the takeover to end
            # One lease's refused resume escalates that lease alone; the other intents still resume.
            Attempt(ctx, lease).escalating_refused_launch(
                lambda lease=lease: DormantSession(ctx, lease).restart_or_release(Fenced(takeovers)),
                via="restart-resume",
            )
