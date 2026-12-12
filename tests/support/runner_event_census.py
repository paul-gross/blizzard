"""The write-protocol census — every write-only member
:class:`~blizzard.runner.stores.IWriteRunnerStore` requires, whether declared on
its own class body or on a concept Protocol it inherits (e.g.
:class:`~blizzard.runner.leases.record.IWriteLeaseRecordRepository`), mapped to
either the event kind its mutation publishes (:class:`Published`) or a stated reason it
publishes nothing (:class:`Silent`). Exhaustiveness is carried by
``tests/unit/runner/test_write_protocol_census.py``, this module's only reader — which is also
why it lives under ``tests/``, not ``src/``: no runtime importer."""

from __future__ import annotations

from dataclasses import dataclass

from blizzard.foundation.runner_event_types import RunnerEventType


@dataclass(frozen=True)
class Published:
    """This write causes ``kind`` to publish, from ``where``."""

    kind: str
    where: str


@dataclass(frozen=True)
class Silent:
    """This write publishes nothing, for the stated ``reason``."""

    reason: str


Disposition = Published | Silent

#: The elapsed-time-derived samplers' and beats' shared reason — staleness bound is
#: `polling.ts`'s own to state (`bzh:one-prose-home`), not restated here.
_ELAPSED_TIME_DERIVED = (
    "elapsed-time-derived state (D7): eventing it would restore the request rate this "
    "change exists to remove, so the client re-derives it from elapsed time against an "
    "anchor timestamp the panel's own poll backstop refreshes, not continuously live."
)

#: The transcript lane's shared reason — it keeps its own poll (the falsified-claims table's one exception).
_TRANSCRIPT_LANE_POLLS = (
    "the transcript lane keeps its own poll (`transcript.query.ts`) rather than joining "
    "this stream; no kind in the vocabulary represents a transcript-lane write."
)

#: The reason every internal capability/auth/bookkeeping write gives — never rendered by any
#: read surface the panel calls, so no kind announces it.
_INTERNAL_BOOKKEEPING = (
    "internal bookkeeping with no client-facing read surface; no kind in the vocabulary represents it."
)

#: The three retention prunes' shared reason — see
#: `IWriteOutboundRepository.prune_outbound` and its siblings for the retention contract.
_RETENTION_PRUNE = (
    "RetentionPrune.run (runner/lifecycle/retention.py) — a prune changes no client-facing read's answer "
    "(issue #520), so there is nothing for a kind to announce."
)

#: The full census over ``IWriteRunnerStore``'s own-declared members — keyed by the
#: method names ``tests/unit/runner/test_write_protocol_census.py`` introspects at runtime.
WRITE_PROTOCOL_CENSUS: dict[str, Disposition] = {
    # --- lease lifecycle ---------------------------------------------------
    "record_graph_artifacts": Silent(
        "Spawner._mint (runner/lifecycle/spawn.py) — the pinned mint's graph-scoped declarations, "
        "read only by the worker's own scoped artifact verb; no panel-facing kind represents it."
    ),
    "record_mint": Published(
        RunnerEventType.LEASE_CHANGED, "Spawner._mint (runner/lifecycle/spawn.py) — cause='created', after the commit"
    ),
    "record_shell_running": Published(
        RunnerEventType.LEASE_CHANGED,
        "advance_shell (runner/lifecycle/shell_run.py) — cause='spawned', after recording the supervisor identity.",
    ),
    "record_spawn": Published(
        RunnerEventType.LEASE_CHANGED,
        "Spawner.spawn (runner/lifecycle/spawn.py) and DormantSession._wake (runner/lifecycle/dormant.py) "
        "— cause='spawned', once the pid is durable; the 'created' mint alone leaves the "
        "spawning->running flip unannounced, since the lease is already visible but not yet live.",
    ),
    "record_provisional_spawn": Silent(
        _INTERNAL_BOOKKEEPING + " (a two-phase spawn's phase-one launch facts — pid, start "
        "time, process group — durable before identity is known; the spawning->running flip "
        "is announced only once record_identified_spawn lands, mirroring record_spawn's own "
        "single publish at the FULLY spawned point, never a partial one)."
    ),
    "record_identified_spawn": Published(
        RunnerEventType.LEASE_CHANGED,
        "Spawner.spawn (runner/lifecycle/spawn.py) — cause='spawned', once a two-phase spawn's "
        "authoritative session id is durable; the phase-two counterpart of record_spawn's own "
        "publish, for the fresh-mint path that splits launch from identity (D1/D2).",
    ),
    "record_identity_failed": Silent(
        _INTERNAL_BOOKKEEPING + " (marks a provisional generation's identity as never having "
        "arrived; the attempt's own failure is what Attempt.fail announces via its usual "
        "closure/event path, not this write)."
    ),
    "record_closure": Published(
        RunnerEventType.LEASE_CHANGED,
        "Attempt.close (runner/lifecycle/attempt.py) — cause=the closure reason itself, which IS "
        "the LeaseChangeCause vocabulary (transitioned/reaped/failed/escalated/parked/released); "
        "reason='escalated' additionally publishes escalation-changed(opened) at the same site. "
        "When `close()` is given an operational `event` (a retry or an exhausted-retries "
        "escalation), the write also buffers it to outbound_buffer, additionally announced as "
        "fact-changed(kind='event.recorded') at the same site (blizzard#317 review round 4, F1 — "
        "was buffered with no fact-changed announcement, the same defect class as "
        "record_local_pause/record_usage/record_context_sample/record_external_usage_attempt "
        "below).",
    ),
    "record_resume_intent": Silent(_INTERNAL_BOOKKEEPING + " (restart-resume marking)"),
    "record_resume_clear": Silent(_INTERNAL_BOOKKEEPING + " (restart-resume marking)"),
    "record_mint_owner": Silent(_INTERNAL_BOOKKEEPING + " (a mint's harness owner, read back by a retry)"),
    "record_session_end": Silent(_INTERNAL_BOOKKEEPING + " (crash-recovery's declared-done fact)"),
    "record_lease_token": Silent(_INTERNAL_BOOKKEEPING + " (capability-token hash)"),
    "record_session_preamble": Silent(_INTERNAL_BOOKKEEPING + " (prompt-fingerprint cache)"),
    "record_nudge_fired": Silent(_INTERNAL_BOOKKEEPING + " (judgement's once-per-attempt nudge guard)"),
    "record_check_results": Silent(_INTERNAL_BOOKKEEPING + " (judgement's checks-at-exit rows)"),
    "record_checks_ran": Silent(_INTERNAL_BOOKKEEPING + " (judgement's checks-ran marker)"),
    "record_elicitation_launch": Silent(_INTERNAL_BOOKKEEPING + " (the detached elicitation's in-flight record)"),
    "record_elicitation_started": Silent(_INTERNAL_BOOKKEEPING + " (the elicitation's pid, once Popen returns)"),
    "record_elicitation_relaunch": Silent(_INTERNAL_BOOKKEEPING + " (a lost elicitation's retry record)"),
    "clear_elicitation": Silent(_INTERNAL_BOOKKEEPING + " (retiring a collected or closed-out elicitation record)"),
    "record_boundary_open": Silent(
        _INTERNAL_BOOKKEEPING + " (blizzard#437 — a transcript invocation boundary, runner-local recovery"
        " bookkeeping never read by any panel surface)"
    ),
    "close_boundaries_for_lease": Silent(
        _INTERNAL_BOOKKEEPING + " (blizzard#437 D11 — closing a lease's invocation boundaries)"
    ),
    "record_boundary_advance": Silent(
        _INTERNAL_BOOKKEEPING + " (an append-only advance of a standing judge boundary's start across a"
        " judge park or backoff resume, runner-local recovery bookkeeping)"
    ),
    "record_overload": Published(
        RunnerEventType.LEASE_CHANGED,
        "throttle/overload.py's _record (blizzard#595) — cause='dormant', the same LeaseActivity.state "
        "flip record_park/record_pause_park already publish, reached on the streak entering a "
        "backoff wait. Silent on a fall-through: the streak limit is reached, not a new dormancy.",
    ),
    "record_reset": Silent(
        _INTERNAL_BOOKKEEPING + " (blizzard#595 — closing an open overload streak on a clean exit;"
        " a lease already reads as not-backing-off the moment its own overload facts are all closed"
        " or superseded, so this write flips no LeaseActivity.state a client has not already re-read)"
    ),
    # --- asks ----------------------------------------------------------------
    "record_ask": Published(
        RunnerEventType.ASK_CHANGED,
        "POST /runners/{runner_id}/api/leases/{lease_id}/asks (runner/api/asks.py) — cause='asked'",
    ),
    "record_park": Published(
        RunnerEventType.LEASE_CHANGED,
        "DormantSession.park_on_ask (runner/lifecycle/dormant.py) — cause='dormant'. The ask itself "
        "is already visible from record_ask's own 'asked' frame, but this write separately flips "
        "LeaseActivity.state (runner/leases/activity.py) to 'parked' via parked_lease_ids(), which GET "
        "/api/leases renders as the row's headline label — a real leases-rail transition, "
        "distinct from open_asks()'s own unaffected derivation.",
    ),
    "record_park_resume": Published(
        RunnerEventType.ASK_CHANGED,
        "DormantSession.on_answer (runner/lifecycle/dormant.py) — cause='answered', the answer that "
        "actually resumed the session. The same method is also called from Attempt.abandon "
        "(runner/lifecycle/attempt.py) to retire a stranded park with no answer — silent there, since "
        "the ask was not answered and that lease's own lease-changed(released) frame already "
        "prompts a re-read.",
    ),
    # --- operator pause (local + hub-mirrored) --------------------------------
    "record_pause_park": Published(
        RunnerEventType.LEASE_CHANGED,
        "Attempt.park_paused (runner/lifecycle/attempt.py) — cause='dormant', the same "
        "LeaseActivity.state flip record_park causes above, reached via the operator-pause path "
        "instead of an ask. The hub-sourced pause fact D7 already covers is a different render "
        "(the chunk-detail pause banner) — this frame is for the leases-rail state, which that "
        "one does not stale.",
    ),
    "record_pause_park_resume": Silent(
        "fires in two shapes: unpausing a lease that is also ask-parked clears only the pause "
        "half — parked_lease_ids() stays true (still ask-parked), so no read-surface state "
        "changes; unpausing any other lease calls DormantSession._wake first, whose own "
        "record_spawn already publishes lease-changed(cause='spawned') for the state flip — this "
        "write's own effect is already announced either way."
    ),
    "set_hub_paused": Silent(
        "mirrors the hub's pause brake locally; no kind in the vocabulary represents it — "
        "backstop-bounded staleness, `polling.ts`'s own claim to state (`bzh:one-prose-home`)."
    ),
    "record_served_projects": Silent(
        "records the hub's answer to the projects a registration the PULL already made declared; no kind "
        "in the vocabulary represents it — status reads it on its next poll, as it reads the identity row."
    ),
    "record_runner_identity": Silent(
        "records the id and name of a registration the PULL already made; no kind in the vocabulary "
        "represents it — the panel reads it on its next poll, as it reads the mirrored hub pause."
    ),
    "record_local_pause": Published(
        RunnerEventType.FACT_CHANGED,
        "SpendCeilingCheck.run and patch_runner (runner/throttle/spend_ceiling.py, runner/api/control.py) — kind is "
        "the write's own report_kind (runner.locally_paused/resumed). The runner's own pause brake "
        "(issue #43/#61b) is distinct from the hub-sourced pause fact D7 already covers via the "
        "chunk-detail backstop; this frame is for the fact-log row this write always buffers "
        "(blizzard#317 review round 4, F1 — was wrongly Silent, since the write's own outbound_buffer "
        "insert bypassed enqueue_outbound and so went unannounced).",
    ),
    "locked": Silent("opens the lease-locked unit; it writes no fact itself."),
    "locked_brakes": Silent("opens the locked brake transaction; it writes no fact itself."),
    "locked_takeover": Silent("opens the takeover-locked unit; it writes no fact itself."),
    "binding_recovery_pending": Silent("reads pending recovery under the takeover lock."),
    "takeover_scope_current": Silent("reads the current takeover scope under the takeover lock."),
    "recovery_lease_ask_clear": Silent("reads the lease and ask state under the takeover lock."),
    "lease_less_release_allowed": Silent("reads whether a lease-less release is allowed under the takeover lock."),
    "local_brake_locked": Silent("a read of the brake on a locked transaction."),
    "record_local_pause_locked": Published(
        RunnerEventType.FACT_CHANGED,
        "PauseService.engage and PauseService.set_local_pause (runner/throttle/pause.py) — kind is the write's "
        "own report_kind. Announced after the transaction commits.",
    ),
    # --- escalations -----------------------------------------------------------
    "record_escalation_closure": Published(
        RunnerEventType.ESCALATION_CHANGED,
        "OwnershipReconcile._reconcile_escalations (runner/lifecycle/ownership_reconcile.py) — cause='closed'",
    ),
    "record_requeue": Silent(
        "clears only the internal pending-requeue mark that gates FILL's interrupted-claim "
        "resume (`pending_requeue_chunk_ids`); the escalation itself stays open, per "
        "ParkedEscalation's own derivation, until the retry's lease mint supersedes it — which "
        "Spawner's own lease-changed(created) frame announces."
    ),
    # --- takeovers ---------------------------------------------------------------
    "record_takeover": Published(
        RunnerEventType.TAKEOVER_CHANGED, "TakeoverService.open (runner/lifecycle/takeover.py) — cause='opened'"
    ),
    "record_takeover_entry": Silent(_INTERNAL_BOOKKEEPING + " (the entry fact; the open already published)"),
    "record_takeover_end": Published(
        RunnerEventType.TAKEOVER_CHANGED,
        "TakeoverService.close (runner/lifecycle/takeover.py) and OwnershipReconcile._reconcile_takeovers "
        "(runner/lifecycle/ownership_reconcile.py) — both cause='closed', the CLI's own end and the hub-terminal "
        "supersession.",
    ),
    # --- environments --------------------------------------------------------------
    "record_binding": Published(
        RunnerEventType.ENVIRONMENT_CHANGED, "ReadyQueue._bind (runner/lifecycle/claim.py) — cause='bound'"
    ),
    "record_bindings": Published(
        RunnerEventType.ENVIRONMENT_CHANGED, "ReadyQueue._bind (runner/lifecycle/claim.py) — cause='bound' per binding"
    ),
    "record_binding_release": Silent(_INTERNAL_BOOKKEEPING + " (durable lease-less release intent)"),
    "complete_binding_release": Silent(_INTERNAL_BOOKKEEPING + " (completes the lease-less release intent)"),
    "record_binding_recovery": Silent(_INTERNAL_BOOKKEEPING + " (durable binding recovery intent)"),
    "complete_binding_recovery": Silent(_INTERNAL_BOOKKEEPING + " (completes the binding recovery intent)"),
    "complete_bindings": Silent(
        "CompleteHeldBindings.run (runner/loop/steps.py) fills a held binding's workspace and project, which "
        "no panel read renders; no kind in the vocabulary represents it."
    ),
    "record_release": Published(
        RunnerEventType.ENVIRONMENT_CHANGED,
        "EnvironmentRelease.release_chunk/release_binding (runner/lifecycle/env_release.py) — cause='released'",
    ),
    # --- outbound facts --------------------------------------------------------------
    "enqueue_outbound": Published(
        RunnerEventType.FACT_CHANGED,
        "OutboundFacts._enqueue (runner/hub/outbound.py), and TakeoverService.open's own fence-"
        "bump enqueue (runner/lifecycle/takeover.py) — every hub-bound fact enqueued.",
    ),
    "ack_outbound": Published(
        RunnerEventType.FACT_CHANGED,
        "OutboundDrain._ack (runner/lifecycle/drain.py) — the same seq re-announced. "
        "FactChangedPayload carries no acked state itself (D6), but the fact log's own ✓/· "
        "flush marker reads `acked_at` off the row this re-read fetches, so leaving this "
        "silent stales that marker until the next backstop poll.",
    ),
    "ack_shell_mint": Published(
        RunnerEventType.FACT_CHANGED,
        "OutboundDrain._flush_run (runner/lifecycle/drain.py) — isolated mint disposition and ack committed.",
    ),
    "ack_outbound_batch": Published(
        RunnerEventType.FACT_CHANGED,
        "OutboundDrain._ack_run (runner/lifecycle/drain.py) — every seq in one delivered generic-"
        "kind run, re-announced the same as `ack_outbound`'s own single-seq case (issue #522).",
    ),
    # --- liveness/usage/context — the elapsed-time-derived samplers ------------
    "record_daemon_liveness": Silent(_ELAPSED_TIME_DERIVED + " (the daemon's own tick beat)"),
    "record_heartbeat": Silent(_ELAPSED_TIME_DERIVED + " (a worker's tool-call beat, named explicitly in D7)"),
    "prune_outbound": Silent(_RETENTION_PRUNE),
    "prune_heartbeats": Silent(_RETENTION_PRUNE),
    "prune_execution_observations": Silent(_RETENTION_PRUNE),
    "prune_external_usage_samples": Silent(_RETENTION_PRUNE),
    "record_usage": Published(
        RunnerEventType.FACT_CHANGED,
        "UsageRecorder.record_sample (runner/usage/recorder.py) — kind='usage.recorded'. D7 names the "
        "usage *sampler's own elapsed-time readout* as backstop-bounded, but this write also always "
        "buffers a fact-log row (except on an exact-replay idempotent no-op, which enqueues nothing "
        "to announce) — a different render this frame covers (blizzard#317 review round 4, F1 — was "
        "wrongly Silent under a reason that addressed only the sampler, not the fact-log row the "
        "same write also creates by inserting into outbound_buffer directly, bypassing "
        "enqueue_outbound).",
    ),
    "record_context_sample": Published(
        RunnerEventType.FACT_CHANGED,
        "ContextSampleSweep._sample (runner/usage/context_sample.py) — kind='event.recorded', only on a first "
        "crossing (report_kind is empty otherwise, and nothing is enqueued to announce then). D7's "
        "elapsed-time-derived reason covers the sampler's own cadence, not this occasional fact-log "
        "row (blizzard#317 review round 4, F1 — same class as record_usage above).",
    ),
    "record_execution_observation": Published(
        RunnerEventType.FACT_CHANGED,
        "ExecutionObservationSweep._observe (runner/lifecycle/execution_observation.py) — kind='event.recorded', "
        "only when the observation raises a no-progress warning (report_kind is empty otherwise, and nothing is "
        "enqueued to announce then). The sampler's own cadence is elapsed-time-derived, not this occasional row.",
    ),
    "record_external_usage_attempt": Published(
        RunnerEventType.FACT_CHANGED,
        "ExternalUsageAttemptLane.record (runner/usage/external_usage_sample.py), called by ExternalUsageSamplePass "
        "once per declared subscription per cadence on an unregistered host, through the first registered runner's "
        "attempt handle — kind='external_subscription_usage.sampled' or "
        "'.missed', published through the reporting runner's own event publisher. `slug` keys the row to its own "
        "declaration, so one subscription's attempt never announces, or advances the cadence of, another's. D7's "
        "elapsed-time-derived reason covers the sampler's own cadence, not this occasional fact-log row.",
    ),
    "record_host_external_usage_attempt": Silent(
        "ExternalUsageAttemptLane.record (runner/usage/external_usage_sample.py) on a registered host — the attempt and its report ride the "
        "host's own lane, which no runner's board or SSE stream carries."
    ),
    "record_host_high_water": Silent(
        "HostLaneDrain (runner/lifecycle/host_lane_drain.py), once per answered push — the host's own lane, which "
        "no runner's board or SSE stream carries."
    ),
    "record_host_identity": Silent(
        "the host's registration step, once, from its first answered report — the identity is the host's own, "
        "which no runner's board or SSE stream carries."
    ),
    "seed": Silent(
        "the host record's seed at a host's start (HostSettingsSeeder, runner/host_seeding.py), before any runner is built — "
        "the host's own settings, which no runner's board or SSE stream carries."
    ),
    "write": Silent(
        "HostSettingsAuthoring.edit (runner/settings/authoring.py) — the host's own settings record, which no "
        "runner's board or SSE stream carries; each pass reads it at its start."
    ),
    "merge_host_rows_locked": Silent(
        "a runner transfer's copy, offline, with no daemon running — host rows merged into a store, which no runner's "
        "board or SSE stream carries."
    ),
    "record_host_ingest_locked": Silent(
        "a runner transfer's copy, offline, with no daemon running — the host's own ingest record, which no runner's "
        "board or SSE stream carries."
    ),
    "host_admitted_locked": Silent(
        "a runner's admission (runner/store/internal/runner_admission_store.py) — which runners the host holds, which "
        "no runner's board or SSE stream carries."
    ),
    "seal_admitted_locked": Silent(
        "a runner's admission (runner/store/internal/runner_admission_store.py) — a runner's sealed hub token, which "
        "no runner's board or SSE stream carries."
    ),
    "host_carried_locked": Silent(
        "a runner transfer's copy, offline, with no daemon running — which runners the host holds, which no runner's "
        "board or SSE stream carries."
    ),
    "seal_carried_locked": Silent(
        "a runner transfer's copy, offline, with no daemon running — a runner's sealed hub token, which no runner's "
        "board or SSE stream carries."
    ),
    "drop_removed_locked": Silent(
        "a runner's row removal, offline, with no daemon running — its sealed hub token and its hosting, which no "
        "runner's board or SSE stream carries."
    ),
    "seal_if_absent": Silent(
        "the host's token import at start — a runner's sealed hub token, which no runner's board or SSE stream carries."
    ),
    "replace": Silent(
        "a runner's token replacement by its operator — a runner's sealed hub token, which no runner's board or SSE "
        "stream carries."
    ),
    "drop": Silent(
        "a runner ingest's removal from its source, offline, with no daemon running — a runner's sealed hub token "
        "and its hosting, which no runner's board or SSE stream carries."
    ),
    "host": Silent(
        "the host's seed at start — which runners the host holds, which no runner's board or SSE stream carries."
    ),
    "append_fact": Silent(
        "a runner's retirement on a stopped host — which runners the host holds, which no runner's board or SSE "
        "stream carries."
    ),
    "record_retired": Silent(
        "a retirement the running host notices at its hub (runner/hosting/retirement.py) — which runners the host "
        "holds, which no runner's board or SSE stream carries; the host tick drains the runner."
    ),
    "apply": Silent(
        "a workspace or subscription record's write (runner/host_records/service.py), at the seed or by its operator — "
        "the host's configuration, which no runner's board or SSE stream carries; the host tick takes it up."
    ),
    "claim_credential_renewal": Silent(
        "CredentialRenewalPass (runner/usage/credential_renewal.py) — runner-local diagnostics only: no kind "
        "in the vocabulary represents a renewal, nothing reaches the fact log, and the panel's subscriptions "
        "rail polls the dashboard read."
    ),
    "record_credential_renewal_outcome": Silent("the same runner-local renewal diagnostics, closing its claim."),
    "prune_credential_renewals": Silent(_RETENTION_PRUNE),
    "record_usage_limit_mark": Silent(
        "the usage-limit path's mark (runner/lifecycle/usage_limit.py) — a floor fact the gate reads before each "
        "start; the lease's park beside it is what the board sees, and no kind in the vocabulary represents a mark."
    ),
    "record_floor_clear": Silent(
        "a floor opened by hand (the clear route) — a floor fact the gate reads before each start; no kind in the "
        "vocabulary represents a clear."
    ),
    "prune_usage_limits": Silent(_RETENTION_PRUNE),
    # --- operator config -------------------------------------------------------------
    "set_workspace_prompt": Silent("operator-set runtime config; no kind in the vocabulary represents it."),
    "clear_workspace_prompt": Silent("the same operator-set runtime config, removed; no kind represents it either."),
    "set_route_token": Silent(_INTERNAL_BOOKKEEPING + " (won-claim capability token)"),
    # --- worker-submitted artifacts ---------------------------------------------------
    "record_attachment": Silent(
        "no kind represents a worker-submitted artifact; the chunk-detail view the panel reads "
        "is hub-sourced from the completion submission, not this runner-local staging fact."
    ),
    "record_git_commit_declaration": Silent("same as record_attachment — worker-local staging, no matching kind."),
    "record_selftest_result": Silent(
        _INTERNAL_BOOKKEEPING + " (blizzard#438 — a harness's just-completed selftest run, consumed by the"
        " harness-health evaluator in a later phase, not by any panel surface today)"
    ),
    # --- the lease trace sweep ---------------------------------------------------------
    "append_trace_cursor": Silent(
        _INTERNAL_BOOKKEEPING + " (LeaseTraceSweep.sweep, runner/tracing/sweep.py — the export cursor)"
    ),
    "record_trace_latch": Silent(
        "LeaseTraceSweep._latch (runner/tracing/sweep.py) runs off the loop with no event broker; "
        "the report row it buffers reaches the local fact log's poll backstop and the hub's event log, "
        "never a live frame."
    ),
    # --- the transcript lane — its own poll, no kind in this vocabulary ----------------
    "mark_transcript_record_truncated": Silent(_TRANSCRIPT_LANE_POLLS),
    "stop_transcript_segment_shipping": Silent(_TRANSCRIPT_LANE_POLLS),
    "mark_sidechain_dropped_warned": Silent(_TRANSCRIPT_LANE_POLLS),
    "record_transcript_deltas": Silent(_TRANSCRIPT_LANE_POLLS),
    "open_transcript_segment": Silent(_TRANSCRIPT_LANE_POLLS),
    "finalize_transcript_segment": Silent(_TRANSCRIPT_LANE_POLLS),
    "advance_transcript_cursor": Silent(_TRANSCRIPT_LANE_POLLS),
    "ack_transcript_outbound": Silent(_TRANSCRIPT_LANE_POLLS),
    "ack_transcript_outbound_batch": Silent(_TRANSCRIPT_LANE_POLLS),
}
