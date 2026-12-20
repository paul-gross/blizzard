"""Provider-overload classification and backoff.

Shared by a worker generation's own exit and a judge elicitation's own exit: both react to
an overload fact the same way — record it and, short of the streak limit, resume in place
after a bounded, growing wait, spending no retry and bumping no epoch. Imports neither
``judgement`` nor ``dormant`` (a composition boundary)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.adapter import IHarnessProviderOverload
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.overload import ProviderOverload
from winter_fleet.runner.harness.registry import (
    IHarnessProviderOverloadRegistry,
    UnavailableHarnessError,
    UnknownHarnessError,
)
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.overload import InvocationKind, IWriteOverloadRepository, OverloadStreak

__all__ = [
    "OverloadConfig",
    "OverloadContext",
    "OverloadStores",
    "classify_judge_overload",
    "classify_worker_overload",
    "record_judge_overload",
    "record_worker_overload",
    "reset_if_streak_open",
]

_log = get_logger("winter_fleet.runner.loop")


class OverloadStores(Protocol):
    @property
    def overload(self) -> IWriteOverloadRepository: ...


class OverloadConfig(Protocol):
    """The runner's provider-overload backoff settings."""

    @property
    def overload_backoff_base_seconds(self) -> int: ...
    @property
    def overload_backoff_cap_seconds(self) -> int: ...
    @property
    def overload_attempts(self) -> int: ...


class OverloadContext(Protocol):
    @property
    def config(self) -> OverloadConfig: ...
    @property
    def stores(self) -> OverloadStores: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def events(self) -> IRunnerEventPublisher | None: ...
    @property
    def harnesses(self) -> IHarnessProviderOverloadRegistry: ...
    def harnesses_for_lease(self, lease_id: str) -> IHarnessProviderOverloadRegistry: ...
    def harnesses_for_judge(self, lease_id: str) -> IHarnessProviderOverloadRegistry: ...


def classify_worker_overload(
    ctx: OverloadContext, lease: Lease, output: str, lines: Sequence[str]
) -> ProviderOverload | None:
    """This generation's own spawn/resume/nudge invocation, classified over its already-read
    ``output`` and transcript ``lines``. ``None`` when not overloaded, or the owner is unresolvable."""
    session = lease.session
    if session is None:
        return None
    harness = _overload_adapter(ctx, session, lease.lease_id)
    if harness is None:
        return None
    return harness.classify_provider_overload(output, lines)


def record_worker_overload(ctx: OverloadContext, lease: Lease, overload: ProviderOverload, *, generation: int) -> bool:
    """Record this worker generation's overload fact. Returns ``True`` iff the lease should
    now back off in place — ``False`` on the streak's fall-through."""
    return _record(
        ctx, lease, overload, generation=generation, invocation_kind="worker", invocation_identity=str(generation)
    )


def classify_judge_overload(
    ctx: OverloadContext, lease: Lease, output: str, lines: Sequence[str]
) -> ProviderOverload | None:
    """This generation's own judge elicitation, classified over its already-read ``output`` and
    transcript ``lines`` — ``None`` when not overloaded."""
    session = lease.session
    if session is None:
        return None
    harness = _overload_adapter(ctx, session, lease.lease_id, judge=True)
    if harness is None:
        return None
    return harness.classify_provider_overload(output, lines)


def record_judge_overload(
    ctx: OverloadContext, lease: Lease, overload: ProviderOverload, *, generation: int, invocation_identity: str
) -> bool:
    """Record this judge elicitation's overload fact. Returns ``True`` iff the lease should
    now back off in place — ``False`` on the streak's fall-through."""
    return _record(
        ctx, lease, overload, generation=generation, invocation_kind="judge", invocation_identity=invocation_identity
    )


def reset_if_streak_open(ctx: OverloadContext, lease: Lease) -> None:
    """Close an open streak on a clean exit — written only when one is actually open,
    so a lease that has never overloaded never gains a reset row of its own."""
    if OverloadStreak(ctx.stores.overload.overload_streak(lease.lease_id, lease.epoch)).open:
        ctx.stores.overload.record_reset(lease_id=lease.lease_id, epoch=lease.epoch, at=ctx.clock.now())


def _record(
    ctx: OverloadContext,
    lease: Lease,
    overload: ProviderOverload,
    *,
    generation: int,
    invocation_kind: InvocationKind,
    invocation_identity: str,
) -> bool:
    streak = OverloadStreak(ctx.stores.overload.overload_streak(lease.lease_id, lease.epoch))
    candidate = streak.next_fact(
        lease_id=lease.lease_id,
        chunk_id=lease.chunk_id,
        epoch=lease.epoch,
        generation=generation,
        invocation_kind=invocation_kind,
        invocation_identity=invocation_identity,
        at=ctx.clock.now(),
        base_seconds=ctx.config.overload_backoff_base_seconds,
        cap_seconds=ctx.config.overload_backoff_cap_seconds,
        attempts=ctx.config.overload_attempts,
    )
    standing = ctx.stores.overload.record_overload(
        lease_id=candidate.lease_id,
        chunk_id=candidate.chunk_id,
        epoch=candidate.epoch,
        generation=candidate.generation,
        invocation_kind=candidate.invocation_kind,
        invocation_identity=candidate.invocation_identity,
        streak_ordinal=candidate.streak_ordinal,
        observed_at=candidate.observed_at,
        resume_after=candidate.resume_after,
    )
    fact = candidate.settled(standing)
    resume_after = fact.resume_after
    if fact.backing_off:
        if ctx.events is not None:
            # The same `dormant` cause `park_on_ask`/`park_paused` already publish for
            # their own state flips — the SSE corpus gains no new kind.
            ctx.events.publish_lease_changed(lease.lease_id, lease.chunk_id, cause="dormant")
        _log.warning(
            "provider overload — backing off in place",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            invocation_kind=invocation_kind,
            streak=fact.streak_ordinal,
            backoff_limit=ctx.config.overload_attempts,
            resume_after=iso_utc(resume_after) if resume_after is not None else None,
            detail=overload.detail,
        )
    else:
        _log.warning(
            "provider overload — streak limit reached, falling through",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            invocation_kind=invocation_kind,
            streak=fact.streak_ordinal,
            backoff_limit=ctx.config.overload_attempts,
            detail=overload.detail,
        )
    return fact.backing_off


def _overload_adapter(
    ctx: OverloadContext, session: SessionReference, lease_id: str, *, judge: bool = False
) -> IHarnessProviderOverload | None:
    """This session's provider-overload classifier, resolved through the registry's own
    ``provider_overload`` accessor (``bzh:seam-size-ceiling``).
    ``None`` on an unresolvable owner, never a raise: a lease already reaching this point has
    exited, and an owner this runner cannot dispatch to is `Judgement`/`Attempt`'s own
    escalation to make, not this classifier's."""
    try:
        harnesses = ctx.harnesses_for_judge(lease_id) if judge else ctx.harnesses_for_lease(lease_id)
        return harnesses.provider_overload(session.harness_id)
    except (UnknownHarnessError, UnavailableHarnessError):
        return None
