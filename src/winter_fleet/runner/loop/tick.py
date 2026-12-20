"""The tick driver — CEILING → REAP → RESUME → PULL → COMPLETE → FILL → ADVANCE → TRANSCRIPT DRAIN →
RETENTION → CONTEXT SAMPLE → EXECUTION OBSERVE.

``tick`` composes the steps in order — the single synchronous pass both the CLI verb and
the periodic daemon driver call. Order is load-bearing throughout — each step's own inline
comment below states why its position matters."""

from __future__ import annotations

import dataclasses
from typing import Protocol

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.harness.capability_snapshot import TickCapabilities
from winter_fleet.runner.hub.chunk_status_cache import MemoizingChunkViewCache
from winter_fleet.runner.lifecycle.identity_check import IdentityCheck, TickScope, tick_scope
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.steps import (
    Advance,
    BindingRecovery,
    CompleteHeldBindings,
    ContextSample,
    ExecutionObserve,
    Fill,
    Pull,
    Reap,
    Resume,
    Retention,
    SpendCeiling,
)
from winter_fleet.runner.tracing.platform import TICK_STEP
from winter_fleet.runner.transcripts.transcript_drain import TranscriptDrain

_log = get_logger("winter_fleet.runner.loop")


class _Step(Protocol):
    def __init__(self, ctx: LoopContext) -> None: ...

    def run(self) -> object: ...


def _traced(ctx: LoopContext, step: type[_Step]) -> None:
    """Run one step under its own span, named for the step class."""
    name = step.__name__
    with ctx.tracer.child(name, {TICK_STEP: name}):
        step(ctx).run()


def tick(ctx: LoopContext) -> None:
    """Run one reconciliation pass. Idempotent; safe to call on startup and per-timer."""
    with ctx.tracer.root("tick"):
        _tick(ctx)


def _tick(ctx: LoopContext) -> None:
    _log.debug("tick start", runner_name=ctx.config.runner_name)
    # Stamp liveness first, so a pass that dies mid-step still leaves the beat
    # proving the daemon reached it — the reference the next startup's scan ages against.
    ctx.host_stores.daemon_liveness.record_daemon_liveness(alive_at=ctx.clock.now())
    # This tick's own memoized chunk-status cache — every step below shares
    # it via the rebound `ctx`, so a chunk read at more than one site this tick costs the
    # hub at most one round-trip. Primed with the ids every reconcile sweep below is about
    # to read anyway, so the common case pays for its reads once, up front.
    # This tick's own capability memo alongside it: PULL's registration push and every
    # FILL claim attempt's peek share one snapshot, so the per-binding binary version
    # probe building one runs once a tick rather than once per outbound call. `ctx.harness_versions`
    # (long-lived, not rebound here) is what keeps that one-per-tick probe from recurring
    # every tick in turn — this memo alone only bounds a single tick's own repeat calls.
    ctx = dataclasses.replace(
        ctx,
        chunk_views=MemoizingChunkViewCache(ctx.hub),
        capabilities=TickCapabilities(ctx.harnesses, ctx.harness_versions, ctx.harness_health),
    )
    # Before any other hub call: until the token is verified to name the configured runner, `ctx.hub`
    # answers every call as an outage, so nothing below can read another runner's chunks as its own.
    _traced(ctx, IdentityCheck)
    # The local steps below run whatever the scope, so the status stays readable.
    scope = tick_scope(ctx.identity_verdict.verdict(), registration_checks=ctx.identity_verdict.registration_checks())
    if scope is TickScope.RUN_ALL:
        ctx.chunk_views.prime(_primed_chunk_ids(ctx))
    elif scope is TickScope.REGISTRATION_ONLY:
        _traced(ctx, Registration)
    # The spend-ceiling kill-switch — first, so it brakes the same tick it fires in.
    _traced(ctx, SpendCeiling)
    if scope is TickScope.RUN_ALL:
        _traced(ctx, BindingRecovery)
        _traced(ctx, Reap)  # startup recovery IS reap running early
        _traced(ctx, Resume)  # before ADVANCE — else a killed-mid-work worker reads as done
        _traced(ctx, Pull)
        # Before FILL: a held row still lacking its workspace or project is completed first, so the
        # store FILL adds to holds every binding fully named that can be.
        _traced(ctx, CompleteHeldBindings)
        _traced(ctx, Fill)
        _traced(ctx, Advance)
        # After every fact-lane-draining step — bounded (the real bound is in
        # `src/winter_fleet/runner/transcripts/transcript_drain.py`), so it delays nothing fleet-truth-bearing.
        _traced(ctx, TranscriptDrain)
    # Not load-bearing: each prune preserves what this tick's other readers see
    # — placed here only so a fact just enqueued isn't pruned the same tick it lands.
    _traced(ctx, Retention)
    # Observation only, so its position is not load-bearing: it gates nothing and nothing
    # reads its samples. Placed after ADVANCE so a lease that finished this tick is already
    # closed and not sampled one last time on its way out.
    _traced(ctx, ContextSample)
    # Observation only, beside CONTEXT SAMPLE and for the same reason: after ADVANCE, so a lease that
    # finished this tick is not observed on its way out. REAP reads what it records from the next tick on.
    _traced(ctx, ExecutionObserve)
    _log.debug("tick end", runner_name=ctx.config.runner_name)


def _primed_chunk_ids(ctx: LoopContext) -> set[str]:
    """The chunk ids this tick's reconcile sweeps and held-chunk poll are about to read
    anyway — primed in one batch call so their own first ``get()`` each is a cache hit."""
    return (
        ctx.stores.lease_record.active_lease_chunk_ids()
        | ctx.stores.escalations.open_escalation_chunk_ids()
        | ctx.stores.takeover.open_takeover_chunk_ids()
        | set(ctx.stores.environments.live_tenure_chunk_ids())
    )
