"""The runner store's SQLAlchemy metadata — the target for its Alembic tree.

Facts only, status derived (``bzh:facts-not-status``). Timestamps come from the injected
clock, never a ``server_default`` (``bzh:injected-clock``); portable-SQL surface only
(``bzh:sql-portable``).

Every runner-scoped table carries ``runner_id``, the hub-minted id of the runner whose row it is (``runner_identity``
names it in its own ``runner_id``), and no row is without one. What identifies a row within a runner leads with it: the
two outboxes count ``seq`` per runner, so their key is ``(runner_id, seq)``, drawn from ``outbox_counters``."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    false,
)

from winter_fleet.foundation.store.utc import UtcDateTime

metadata = MetaData()

shell_attempt_events = Table(
    "shell_attempt_events",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("lease_id", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("at", UtcDateTime(), nullable=False),
    Column("route_id", String),  # waiting: a retry may not cross into another route
    Column("supervisor_pid", Integer),
    Column("boot_id", String),
    Column("start_ticks", BigInteger),
    Column("incarnation", String),
    PrimaryKeyConstraint("runner_id", "lease_id", "kind"),
    info={"scope": "runner", "owner": "leases"},
)

Index("ix_shell_attempt_events_lease", shell_attempt_events.c.lease_id)

binding_release_intents = Table(
    "binding_release_intents",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("attempt_id", String, nullable=False),
    Column("route_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("workspace_id", String, nullable=False, info={"route_workspace": True}),
    Column("environment_ids", Text, nullable=False),
    Column("binding_ids", Text, nullable=False, info={"refers_to": "env_bindings.id", "reference_list": True}),
    Column("kind", String, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
    info={"scope": "runner", "owner": "binding_recovery"},
)

binding_release_completions = Table(
    "binding_release_completions",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("attempt_id", String, nullable=False),
    Column("route_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("completed_at", UtcDateTime, nullable=False),
    PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
    info={"scope": "runner", "owner": "binding_recovery"},
)

binding_recoveries = Table(
    "binding_recoveries",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("attempt_id", String, nullable=False),
    Column("lease_id", String, nullable=False),
    Column("route_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("workspace_id", String, nullable=False, info={"route_workspace": True}),
    Column("environment_ids", Text, nullable=False),
    Column("binding_ids", Text, nullable=False, info={"refers_to": "env_bindings.id", "reference_list": True}),
    Column("recorded_at", UtcDateTime, nullable=False),
    PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
    info={"scope": "runner", "owner": "binding_recovery"},
)

binding_recovery_completions = Table(
    "binding_recovery_completions",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("attempt_id", String, nullable=False),
    Column("lease_id", String, nullable=False),
    Column("route_id", String, nullable=False),
    Column("completed_at", UtcDateTime, nullable=False),
    PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
    info={"scope": "runner", "owner": "binding_recovery"},
)

runner_settings = Table(
    "runner_settings",
    metadata,
    Column("runner_id", String, primary_key=True),
    Column("revision", Integer, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    info={"scope": "runner", "owner": "settings"},
)

runner_setting_entries = Table(
    "runner_setting_entries",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("key", String, nullable=False),
    Column("value", Text, nullable=True),
    Column("at_default", Boolean, nullable=False),
    Column("revision", Integer, nullable=False),
    PrimaryKeyConstraint("runner_id", "key"),
    info={"scope": "runner", "owner": "settings"},
)

runner_setting_changes = Table(
    "runner_setting_changes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("op", String, nullable=False),
    Column("door", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("apply_id", String, nullable=True),
    Column("diff", Text, nullable=False),
    info={"scope": "runner", "owner": "settings"},
)
Index("ix_runner_setting_changes_runner_id_id", runner_setting_changes.c.runner_id, runner_setting_changes.c.id)

# --- How a runner transfer treats each host-scoped table (``info["transfer"]``) ---
# A runner-scoped row moves with its runner; a host row belongs to none, so its table declares what a copy does with it.

#: Inserted where the destination holds no row under the same primary key.
HOST_TRANSFER_MERGE = "merge"
#: Appended under new surrogate keys, references rewritten, unless an otherwise identical row is already held.
HOST_TRANSFER_APPEND = "append"
#: Carried only for the moving runner's workspaces, under the id each takes in the destination.
HOST_TRANSFER_WORKSPACE = "workspace"
#: Never carried: a fact about the source host itself.
HOST_TRANSFER_NONE = "none"

HOST_TRANSFERS = frozenset({HOST_TRANSFER_MERGE, HOST_TRANSFER_APPEND, HOST_TRANSFER_WORKSPACE, HOST_TRANSFER_NONE})

store_locks = Table(
    "store_locks",
    metadata,
    Column("namespace", String, primary_key=True),
    Column("key", String, primary_key=True),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "locks"},
)

# --- Leases (the machine's execution right now) -----------------------------
# Pid alone is ambiguous across reuse, so liveness keys on (pid, process_start_time).

leases = Table(
    "leases",
    metadata,
    Column("lease_id", String, primary_key=True),  # lease_<ulid>
    Column("chunk_id", String, nullable=False),  # the chunk this lease attempt is for
    Column("epoch", Integer, nullable=False),  # incrementing fence, reported to the hub
    Column("pid", Integer, nullable=True),  # filled at spawn-return (phase one of a two-phase spawn)
    Column("process_start_time", String, nullable=True),  # stable across pid reuse
    Column("session_id", String, nullable=True),  # harness-assigned, recorded once identified (phase two)
    Column("harness_id", String, nullable=True),  # owner of session_id; together they identify a concrete session
    Column("pgid", Integer, nullable=True),  # the current generation's owned process group
    Column("created_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    Column("acts_on_hub", Boolean, nullable=False, server_default=false()),  # as the step's envelope said at mint
    info={"scope": "runner", "owner": "leases"},
)
Index("ix_leases_chunk_id_epoch", leases.c.chunk_id, leases.c.epoch)

# --- Environment bindings (chunk -> env ids, from the provider) -------------

env_bindings = Table(
    "env_bindings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chunk_id", String, nullable=False),
    Column("environment_id", String, nullable=False),  # opaque provider id
    Column("workdir", String, nullable=False),  # provider-returned working directory
    Column("bound_at", UtcDateTime, nullable=False),
    Column("workspace_id", String, nullable=True),  # the configured workspace the environment belongs to
    Column("project_id", String, nullable=True),  # the bound chunk's project, as the hub names it
    Column("runner_id", String, nullable=False),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    info={"scope": "runner", "owner": "environments"},
)

# --- Binding targets (the repository branches a binding's environment was prepared at) ---
# One immutable row per repository target the hub named, written in the binding's own transaction.

binding_targets = Table(
    "binding_targets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("binding_id", Integer, ForeignKey("env_bindings.id"), nullable=False, info={"refers_to": "env_bindings.id"}),
    Column("repository_id", String, nullable=False),
    Column("repository_slug", String, nullable=False),
    Column("owner", String, nullable=False),
    Column("repo", String, nullable=False),
    Column("base_branch", String, nullable=False),
    Column("inherited", Boolean, nullable=False),
    Column("history", String, nullable=False, server_default="any"),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "environments"},
)

Index("ix_binding_targets_binding_id", binding_targets.c.binding_id)

# --- Fact counters (the last append sequence each runner issued) ---
# One row per runner, advanced in the transaction that writes a sequenced fact row. The facts a closer is judged against
# its opener by — bind/release, park/resume, requeue/mint — are ordered by `seq`, never by comparing instants.

fact_counters = Table(
    "fact_counters",
    metadata,
    Column("runner_id", String, primary_key=True),
    Column("last_seq", Integer, nullable=False),  # the greatest seq this runner has issued
    info={"scope": "runner", "owner": "seam"},
)

# --- Outbox counters (the last seq each runner's outbox lanes issued) ---
# One row per runner and lane, advanced in the transaction that writes the outbox row. A counter never moves backwards,
# so a pruned row's seq is never issued again.

OUTBOX_LANE_OUTBOUND = "outbound"
OUTBOX_LANE_TRANSCRIPT = "transcript"

outbox_counters = Table(
    "outbox_counters",
    metadata,
    Column("runner_id", String, nullable=False),
    Column("lane", String, nullable=False),  # outbound | transcript
    Column("last_seq", Integer, nullable=False),  # the greatest seq this runner's lane has issued
    PrimaryKeyConstraint("runner_id", "lane", name="pk_outbox_counters"),
    info={"scope": "runner", "owner": "seam"},
)

# --- Outbound buffer (store-and-forward, per-runner monotonic seq) ----------
# One FIFO drain, so a lease fact always precedes the completion minted under it.

outbound_buffer = Table(
    "outbound_buffer",
    metadata,
    Column("seq", Integer, nullable=False, autoincrement=False),  # per-runner monotonic, from outbox_counters
    Column("kind", String, nullable=False),  # lease.minted | completion.submitted | escalation.recorded
    Column("chunk_id", String, nullable=True),  # the correlated chunk, when the fact has one
    Column("lease_id", String, nullable=True),  # the correlated attempt, when the fact has one
    Column("payload", Text, nullable=False),  # the JSON body posted to the matching hub route
    Column("created_at", UtcDateTime, nullable=False),
    Column("acked_at", UtcDateTime, nullable=True),  # NULL = pending; set when the hub acks the seq
    Column("runner_id", String, nullable=False),
    PrimaryKeyConstraint("runner_id", "seq", name="pk_outbound_buffer"),
    # Retention/pending-floor contract: see
    # `IWriteOutboundRepository.prune_outbound`'s own docstring.
    info={"scope": "runner", "owner": "outbound"},
)

# `pending_outbound`/`pending_submission_lease_ids` both filter on
# `acked_at IS NULL` — a live buffer is mostly acked rows behind a small pending tail, so
# this turns both into a search of that tail instead of a scan of the whole table.
Index("ix_outbound_buffer_acked_at_seq", outbound_buffer.c.acked_at, outbound_buffer.c.seq)

# --- Heartbeats (progress detection, machine-local — never leaves the box) ----
# Append-only: a lease's last heartbeat is ``max(beat_at)`` (``bzh:facts-not-status``).

# Retention contract: see IWriteLeaseLivenessRepository.prune_heartbeats.

heartbeats = Table(
    "heartbeats",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),  # the attempt the beat belongs to (WR_LEASE_ID)
    Column("beat_at", UtcDateTime, nullable=False),  # injected-clock stamp of the tool call
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# Serves `max(beat_at) WHERE lease_id = ?`: trailing `beat_at` lets sqlite
# answer that MAX from the index alone, never touching a heartbeat row.
Index("ix_heartbeats_lease_id_beat_at", heartbeats.c.lease_id, heartbeats.c.beat_at)

# --- Lease node context (the node identity of each attempt) ------------------
# One row per lease, written at mint — a lease is one node-step attempt.

lease_context = Table(
    "lease_context",
    metadata,
    Column("lease_id", String, primary_key=True),  # 1:1 with leases.lease_id
    Column("chunk_id", String, nullable=False),
    Column("graph_id", String, nullable=False),
    Column("node_id", String, nullable=False),  # which node this attempt is at
    Column("node_name", String, nullable=False),
    Column("retries_max", Integer, nullable=False),
    Column("checks_timeout_seconds", Integer, nullable=True),  # NULL for leases without a frozen bound
    Column("time_limit_seconds", Integer, nullable=True),  # NULL for leases with no wall-clock limit
    Column("nudges", Integer, nullable=True),  # NULL for leases without a frozen nudge budget
    # The model/effort the session ACTUALLY ran under, never a freshly resolved
    # preference. NULL means *unknown*, never a value.
    Column("session_name", String, nullable=True),
    Column("resolved_model", String, nullable=True),
    Column("resolved_effort", String, nullable=True),
    Column("resolved_compaction_window", String, nullable=True),
    # What the mint's envelope named: the pinned graph's name and the chunk's work refs as a JSON array
    # of `{source, ref, label?}`. NULL means *unknown*; an empty array means none.
    Column("graph_name", String, nullable=True),
    Column("work_refs", Text, nullable=True),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# --- Lease spawns (the spawn generation of each attempt) ----------
# A lease outlives its sessions, so its newest `spawned_at` is the current generation.

lease_spawns = Table(
    "lease_spawns",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),  # the attempt this process was spawned for
    Column("spawned_at", UtcDateTime, nullable=False),  # injected-clock stamp of the spawn-return
    # Observations at this invocation boundary.  A session's owner lives on `leases`; a
    # generation records the executable/version that actually started it.
    Column("harness_id", String, nullable=True),
    Column("harness_version", String, nullable=True),
    # Phase one: launch-time process facts, durable before identity is known;
    # `None` for a generation recorded the single-shot way (`record_spawn`).
    Column("pid", Integer, nullable=True),
    Column("process_start_time", String, nullable=True),
    Column("pgid", Integer, nullable=True),
    # Phase two: set together once identity is confirmed (`bzh:facts-not-status`'s
    # closing-fact shape). A generation with `pid` set and both `NULL` is durably provisional.
    Column("session_id", String, nullable=True),
    Column("identified_at", UtcDateTime, nullable=True),
    # The other way a provisional generation closes: identity never arrived.
    Column("identity_failed_at", UtcDateTime, nullable=True),
    Column("host_settings_revision", Integer, nullable=True),
    Column("runner_settings_revision", Integer, nullable=True),
    Column("transcripts_root", Text, nullable=True),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# --- Lease closures (closed iff a closure fact exists — facts-not-status) -----
# `reason` separates a clean transition from a retry-consuming failure.

lease_closures = Table(
    "lease_closures",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("reason", String, nullable=False),  # transitioned | reaped | failed | escalated
    Column("closed_at", UtcDateTime, nullable=False),
    # Why an escalating closure escalated (an ``EscalationCause``); NULL on every other closure.
    Column("escalation_cause", String, nullable=True),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)
# The trace sweep's window read, in cursor order.
Index("ix_lease_closures_closed_at_lease_id", lease_closures.c.closed_at, lease_closures.c.lease_id)
# The trace drain's first-closure-per-lease read, bounded to the batch's lease ids.
Index("ix_lease_closures_lease_id_id", lease_closures.c.lease_id, lease_closures.c.id)

# --- Trace export cursor and failure latch -----------------------------------
# Append-only; the newest row of each is the cursor's position and the latch's state.

trace_cursor = Table(
    "trace_cursor",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("position_at", UtcDateTime, nullable=False),  # the told lease's first closure time
    Column("lease_id", String, nullable=False),  # empty on an opening row
    Column("span_count", Integer, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)
Index("ix_trace_cursor_recorded_at_id", trace_cursor.c.recorded_at, trace_cursor.c.id)

trace_export_latch = Table(
    "trace_export_latch",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String, nullable=False),  # trace-export-failed | trace-export-recovered
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)
Index("ix_trace_export_latch_recorded_at_id", trace_export_latch.c.recorded_at, trace_export_latch.c.id)
Index(
    "ix_trace_export_latch_kind_recorded_at_id",
    trace_export_latch.c.kind,
    trace_export_latch.c.recorded_at,
    trace_export_latch.c.id,
)

# --- Binding releases (released iff a release fact exists) -------------------
# Held env ids are `env_bindings` minus `binding_releases`.

binding_releases = Table(
    "binding_releases",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chunk_id", String, nullable=False),
    Column("environment_id", String, nullable=False),
    Column("released_at", UtcDateTime, nullable=False),
    Column("lease_epoch_floor", Integer, nullable=True),  # newest local mint when this binding was released
    Column("runner_id", String, nullable=False),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    info={"scope": "runner", "owner": "environments"},
)

# `HELD_BINDING` correlates on this triple's (chunk_id, environment_id) prefix, once per `env_bindings` row asked
# about, and orders by `seq`; the index stays whole, as dropping its trailing column would be a contraction. Without
# it, each read builds sqlite's own ad hoc covering index.
Index(
    "ix_binding_releases_chunk_id_environment_id_released_at",
    binding_releases.c.chunk_id,
    binding_releases.c.environment_id,
    binding_releases.c.released_at,
)

# --- Asks (the worker's local open-ask fact) ---------------------------------
# Recorded before the worker exits, so it is durable by the time the process ends.

# Deliberately unindexed, with `park_facts`, `park_resumes`, `check_results`,
# `checks_ran`, `in_flight_elicitations` below — each near-empty, so a scan beats an index's upkeep.

asks = Table(
    "asks",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),  # WR_LEASE_ID the worker inherited
    Column("chunk_id", String, nullable=False),
    Column("question_id", String, nullable=False),  # qn_<ulid>, runner-minted
    Column("question", Text, nullable=False),
    Column("options", Text, nullable=False),  # JSON list[str] (may be empty)
    Column("session_id", String, nullable=True),  # the session to resume around the answer
    Column("harness_id", String, nullable=True),
    Column("asked_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "asks"},
)

# --- Park / resume (the chunk's dormancy on a question) ----------------------
# Parked while a park_fact references a lease with no later park_resume.

# Deliberately unindexed — see `asks`'s own comment above for why.

park_facts = Table(
    "park_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("question_id", String, nullable=False),  # the ask this park is on
    Column("parked_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "asks"},
)

park_resumes = Table(
    "park_resumes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("question_id", String, nullable=False),
    Column("resumed_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "asks"},
)

# --- Pause park / resume (dormancy on an operator pause) ---------
# A separate table pair: one NULL ``question_id`` would poison a NOT IN subquery.

pause_parks = Table(
    "pause_parks",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("parked_at", UtcDateTime, nullable=False),
    # The in-flight elicitation the park's interrupt signalled, or NULL.
    Column("interrupted_elicitation_id", Integer, nullable=True, info={"refers_to": "in_flight_elicitations.id"}),
    Column("runner_id", String, nullable=False),
    # Why the lease parked: ``usage-limit`` for a usage-limited generation's park, NULL for an operator pause.
    Column("cause", String, nullable=True),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    info={"scope": "runner", "owner": "pause"},
)

pause_park_resumes = Table(
    "pause_park_resumes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("resumed_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    info={"scope": "runner", "owner": "pause"},
)

# --- Resume intent (the restart resume marker) -------------------------------
# Resumes in place under the unchanged lease/epoch/session, consuming no retry budget.

resume_intents = Table(
    "resume_intents",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("marked_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

resume_clears = Table(
    "resume_clears",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("cleared_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# --- Session-end signal (the durable "declared done" fact) -------------------
# Absence, paired with a dead pid, is how startup tells a crash from a clean exit.

session_ends = Table(
    "session_ends",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),  # WR_LEASE_ID the SessionEnd hook inherited
    Column("ended_at", UtcDateTime, nullable=False),  # injected-clock stamp of the session's exit
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# --- Hub control mirror (the declarative pause brake) ------------------------
# A singleton row, mirrored so the last-known directive holds while the hub is unreachable.

hub_control = Table(
    "hub_control",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("paused", Boolean, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    UniqueConstraint("runner_id", name="uq_hub_control_runner_id"),
    info={"scope": "runner", "owner": "pause"},
)

# --- Runner identity (who this runner is at its hub) -------------------------
# A singleton row: the id and name of the latest successful registration, and the tenant the hub
# answered with. Display only — nothing keys or filters on it, and no other table carries a tenant.

runner_identity = Table(
    "runner_identity",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),  # hub-minted rn_<ulid>
    Column("runner_name", String, nullable=False),  # the name the hub recorded at that registration
    Column("registered_at", UtcDateTime, nullable=False),  # injected-clock stamp of the registration
    Column("tenant_id", String, nullable=True),  # the runner's tenant; NULL until a hub that names it answers
    Column("tenant_name", String, nullable=True),  # that tenant's name as the hub last answered it
    # When a hub last answered the served-projects declaration; NULL until one has, which tells "no answer
    # yet" apart from an answer serving nothing (no ``hub_served_projects`` rows either way).
    Column("projects_answered_at", UtcDateTime, nullable=True),
    UniqueConstraint("runner_id", name="uq_runner_identity_runner_id"),
    info={"scope": "runner", "owner": "identity"},
)

# --- Served projects (the hub's latest answer to the runner's declaration) ----
# Replaced whole at each answer, one row per declared entry in declared order. Display only: the hub
# narrows the queue and rechecks claims against its own copy. ``project_id``/``slug``/``name``/``color``
# are NULL for an entry no project answers to; ``color`` also for an answer from a hub that predates it.

hub_served_projects = Table(
    "hub_served_projects",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("position", Integer, nullable=False),
    Column("entry", String, nullable=False),
    Column("project_id", String, nullable=True),
    Column("slug", String, nullable=True),
    Column("name", String, nullable=True),
    Column("color", String, nullable=True),
    Column("answered_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    UniqueConstraint("runner_id", "position", name="uq_hub_served_projects_runner_id_position"),
    info={"scope": "runner", "owner": "served_projects"},
)

# --- Local pause facts (the runner's own brake) -------------------
# Appends rather than upserts; effective paused is the OR with ``hub_control``.

local_pause_facts = Table(
    "local_pause_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("paused", Boolean, nullable=False),  # locally paused derives from the newest fact
    Column("set_at", UtcDateTime, nullable=False),
    Column("set_by", String, nullable=False),
    Column("reason", String, nullable=True),  # None on an unreasoned pause/clear
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "pause"},
)

# --- Workspace prompt override (deprecated) --------------------------
# A present row, empty ``prompt`` included, is its workspace's ``prompt`` when the record is first seeded.

workspace_prompt = Table(
    "workspace_prompt",
    metadata,
    Column("workspace_id", String, primary_key=True),
    Column("prompt", Text, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_WORKSPACE, "deprecated": "0.5", "owner": "workspace_prompt"},
)

# --- Daemon liveness (when the runner was last known alive) -------
# A singleton row: the crash-time reference recovery measures staleness against, not `now - heartbeat`.

daemon_liveness = Table(
    "daemon_liveness",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alive_at", UtcDateTime, nullable=False),  # injected-clock stamp of the newest tick
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "daemon_liveness"},
)

# --- Takeovers (the operator's session over a parked chunk) -------
# Recorded **before** any kill, so no later tick can race the human for the chunk.

takeovers = Table(
    "takeovers",
    metadata,
    Column("takeover_id", String, primary_key=True),  # tko_<ulid>
    Column("chunk_id", String, nullable=False),
    Column("lease_id", String, nullable=True),  # the lease taken over, if any
    Column("session_id", String, nullable=True),  # the session the interactive command resumes
    Column("harness_id", String, nullable=True),
    Column("workdir", String, nullable=False),
    Column("fence_epoch", Integer, nullable=True),  # set only when a live worker was force-killed
    Column("hold_epoch", Integer, nullable=True),  # the chunk's latest epoch when the takeover opened
    Column("opened_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "takeovers"},
)

takeover_ends = Table(
    "takeover_ends",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("takeover_id", String, nullable=False),
    Column("ended_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "takeovers"},
)

# One row per takeover whose entry completed: the commands that displace a live worker ran and the person was
# handed the session. An open takeover with no row here was interrupted mid-entry (startup recovery ends it).
takeover_entries = Table(
    "takeover_entries",
    metadata,
    Column("takeover_id", String, ForeignKey("takeovers.takeover_id"), primary_key=True),
    Column("entered_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "takeovers"},
)

# --- Requeues (the explicit hand-back after a human hold) --------
# Pending while no later lease was minted, so the next fresh spawn consumes it.

requeues = Table(
    "requeues",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chunk_id", String, nullable=False),
    Column("requeued_at", UtcDateTime, nullable=False),  # supersedes an earlier escalation
    Column("runner_id", String, nullable=False),
    Column("seq", Integer, nullable=True),  # the runner's fact append sequence, from fact_counters
    info={"scope": "runner", "owner": "requeues"},
)

# --- Escalation closures (the hub ended a chunk this box escalated — #292) ---
# The one supersession no local lease mint can supply: a terminal chunk is never re-claimed.

escalation_closures = Table(
    "escalation_closures",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chunk_id", String, nullable=False),
    Column("reason", String, nullable=False),  # the hub status observed: `stopped` or `done`
    Column("closed_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "escalations"},
)

# --- Usage facts (cost/token telemetry per invocation) -----------
# Keyed ``(lease_id, generation, kind)``, so a replay writes nothing twice.

usage_facts = Table(
    "usage_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),  # this lease's spawn ordinal (1 = the initial spawn)
    Column("kind", String, nullable=False),  # spawn | resume | judge
    Column("model", String, nullable=False),
    # The invocation's own recorded harness identity — nullable and
    # un-backfilled; NULL declares unknown, never a value.
    Column("harness_id", String, nullable=True),
    Column("harness_version", String, nullable=True),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cache_read_tokens", Integer, nullable=False),
    Column("cache_create_tokens", Integer, nullable=False),
    Column("cost_usd", Float(), nullable=True),  # None = no envelope for this invocation — never fabricated
    Column("reported_cost_usd", Float(), nullable=True),  # the harness's own figure, verbatim, as audit
    # The zero-cost steps' estimate; never summed into cost_usd. Nullable and un-backfilled:
    # NULL is no estimate, or a row from before it was kept.
    Column("estimated_cost_usd", Float(), nullable=True),
    # False = a pre-reading row, whose cost_usd is the harness's figure rather than a share.
    Column("cost_is_share", Boolean, nullable=False, server_default=false()),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    # The effort the invocation was launched at, in its harness's own name — nullable and
    # un-backfilled; NULL declares unknown, never a value.
    Column("effort", String, nullable=True),
    info={"scope": "runner", "owner": "usage"},
)

# --- Route capability tokens (the runner's stash) ---------------
# Only the *current* plaintext, one row per chunk: a fresh claim overwrites the prior.

route_tokens = Table(
    "route_tokens",
    metadata,
    Column("chunk_id", String, nullable=False),
    Column("token", Text, nullable=False),
    Column("acquired_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    PrimaryKeyConstraint("runner_id", "chunk_id", name="pk_route_tokens"),
    info={"scope": "runner", "owner": "tokens"},
)

# --- Lease capability tokens -------------------------------------
# Only the sha256 hash is stored; the plaintext rides the spawn env, never persisted.

lease_tokens = Table(
    "lease_tokens",
    metadata,
    Column("lease_id", String, primary_key=True),
    Column("token_hash", Text, nullable=False),
    Column("minted_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "tokens"},
)
# A request that carries only the token finds its lease by hash.
Index("ix_lease_tokens_token_hash", lease_tokens.c.token_hash)

# --- Attachments (a worker's explicit artifact submission) ------
# Append-only, latest-wins-per-``(lease_id, name)``, so a re-submit is a correction.

attachments = Table(
    "attachments",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("name", String, nullable=False),
    Column("content", Text, nullable=False),
    Column("attached_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "attachments"},
)

# `attachments_for_lease` groups by `name` within one lease's rows for
# `max(id)`; trailing `name`, `id` lets that per-group max come straight off the index.
Index("ix_attachments_lease_id_name_id", attachments.c.lease_id, attachments.c.name, attachments.c.id)

# --- Nudge-fired facts -------------------------------------------
# Written BEFORE the resume it guards, so "at most one nudge per exited generation" survives a crash.

nudge_facts = Table(
    "nudge_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("nudged_at", UtcDateTime, nullable=False),
    Column("exit_generation", Integer, nullable=True),  # NULL for facts recorded before generations were kept
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "checks"},
)

# --- Check results + the checks-ran guard -----------------------
# ``checks_ran`` is written last: a marker implies its result rows exist.

# Both tables deliberately unindexed — see `asks`'s own comment above for why.

check_results = Table(
    "check_results",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("command", Text, nullable=False),
    Column("passed", Boolean, nullable=False),
    Column("output_tail", Text, nullable=False),
    Column("ran_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "checks"},
)

checks_ran = Table(
    "checks_ran",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("ran_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "checks"},
)

# --- In-flight judgement elicitations --------------------------
# One row per (lease_id, epoch) launch: durable BEFORE the process starts, so an
# orphaned Popen is never possible — only an un-armable record-with-no-process gap REAP's
# generic staleness treatment absorbs. `pid`/`process_start_time` land once Popen returns.

# Deliberately unindexed — see `asks`'s own comment above for why.

in_flight_elicitations = Table(
    "in_flight_elicitations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("pid", Integer, nullable=True),
    Column("process_start_time", String, nullable=True),
    Column("pgid", Integer, nullable=True),  # this launch's owned process group
    Column("output_path", String, nullable=False),
    Column("first_launched_at", UtcDateTime, nullable=False),
    Column("relaunch_count", Integer, nullable=False),
    Column("runner_id", String, nullable=False),
    # `pause_parks.interrupted_elicitation_id` names a row of this table by
    # `id`; a bare sqlite `INTEGER PRIMARY KEY` reuses a deleted row's rowid, so this pin
    # keeps that link unambiguous. Recorded `bzh:sql-portable` exemption in
    # blizzard-context:/standards/persistence.md.
    sqlite_autoincrement=True,
    info={"scope": "runner", "owner": "elicitations"},
)

# --- Transcript invocation boundaries -------------------------
# One row per fleet-driven invocation, durable BEFORE it launches. Runner-local only.

invocation_boundaries = Table(
    "invocation_boundaries",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("kind", String, nullable=False),  # spawn | resume | judge | nudge
    Column("start_position", String, nullable=True),  # opaque TranscriptPosition.token; NULL = beginning
    # True only when start_position is NULL because a tail read genuinely failed — never a
    # stand-in for a fresh session's own beginning sentinel.
    Column("start_unreadable", Boolean, nullable=False, server_default=false()),
    Column("opened_at", UtcDateTime, nullable=False),
    Column("closed_at", UtcDateTime, nullable=True),
    Column("closed_reason", String, nullable=True),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "invocation_boundaries"},
)
Index("ix_invocation_boundaries_lease_id", invocation_boundaries.c.lease_id)

# Append-only advances; `superseded_invocation` is the idempotency key.
invocation_boundary_advances = Table(
    "invocation_boundary_advances",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("kind", String, nullable=False),
    Column("superseded_invocation", String, nullable=False),
    Column("start_position", String, nullable=True),
    Column("start_unreadable", Boolean, nullable=False, server_default=false()),
    Column("advanced_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "invocation_boundaries"},
)
Index(
    "ix_invocation_boundary_advances_boundary",
    invocation_boundary_advances.c.lease_id,
    invocation_boundary_advances.c.generation,
    invocation_boundary_advances.c.kind,
)

# --- SSO federation jti replay cache ----------------
# The `jti` primary key alone is the single-use guarantee, enforced by the store.

jwt_jti_seen = Table(
    "jwt_jti_seen",
    metadata,
    Column("jti", String, primary_key=True),
    Column("aud", String, nullable=False),
    Column("expires_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "jti_cache"},
)

# --- Sign-in checks ----------------------------------------------
# Per person the hub signed in to the host's pages: when it last confirmed them, with which role and verbs (a JSON
# array, or NULL from a token without them), and when it last refused them. The row `*` holds the refusal of the host's
# own credential, which ends every session begun before it.

sign_in_checks = Table(
    "sign_in_checks",
    metadata,
    Column("user_id", String, primary_key=True),
    Column("confirmed_at", UtcDateTime, nullable=True),
    Column("role", String, nullable=True),
    Column("verbs", Text, nullable=True),
    Column("refused_at", UtcDateTime, nullable=True),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "sign_in_checks"},
)

# --- Git-commit declarations -------------------------------------
# Latest-wins-per-``(lease_id, repo)``: a chunk may span multiple repos.

git_commit_declarations = Table(
    "git_commit_declarations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("environment_id", String, nullable=False),
    Column("repo", String, nullable=False),
    Column("branch", String, nullable=False),
    Column("commit", String, nullable=False),
    Column("declared_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "git_commit_declarations"},
)

# --- Session preamble facts (the standing prose last sent) ------
# Digests, not the prose (``canon:one-owner``); keyed on the SESSION, not the lease.

session_preamble_facts = Table(
    "session_preamble_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String, nullable=False),
    Column("harness_id", String, nullable=False),
    Column("blizzard_digest", String, nullable=False),  # sha256 of the resolved layer 1
    Column("workspace_digest", String, nullable=False),  # sha256 of the resolved layer 2
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "leases"},
)

# --- External subscription usage samples ------------------------
# One row per sampling *attempt*: a NULL payload still counts toward the cadence.
# `slug` joins a row to its declared subscription; non-nullable — a row that
# predates per-provider subscriptions carries the legacy Anthropic slug.

# Retention contract: see IWriteUsageRepository.prune_external_usage_samples.

external_usage_samples = Table(
    "external_usage_samples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slug", String, nullable=False),
    Column("sampled_at", UtcDateTime, nullable=False),
    Column("payload", Text, nullable=True),  # NULL = this attempt sampled nothing
    # The closed-set SampleMissReason value on a miss, NULL on a successful sample.
    # Read-only for this table's own writer — never derived at read time.
    Column("miss_reason", String, nullable=True),
    info={"scope": "host", "transfer": HOST_TRANSFER_APPEND, "owner": "external_usage"},
)

# `prune_external_usage_samples`'s per-slug newest-attempt lookup reads
# `max(sampled_at) WHERE slug = ?`, mirroring `ix_heartbeats_lease_id_beat_at`.
Index("ix_external_usage_samples_slug_sampled_at", external_usage_samples.c.slug, external_usage_samples.c.sampled_at)

# --- Credential renewals: append-only claim, then outcome (IWriteCredentialRenewalRepository) ---

credential_renewal_claims = Table(
    "credential_renewal_claims",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slug", String, nullable=False),
    Column("claimed_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_APPEND, "owner": "external_usage"},
)

Index(
    "ix_credential_renewal_claims_slug_claimed_at",
    credential_renewal_claims.c.slug,
    credential_renewal_claims.c.claimed_at,
)

credential_renewal_outcomes = Table(
    "credential_renewal_outcomes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # The claim this outcome closes; at most one outcome per claim.
    Column("claim_id", Integer, nullable=False, unique=True, info={"refers_to": "credential_renewal_claims.id"}),
    # The closed-set RenewalResult value: "renewed" or "failed".
    Column("kind", String, nullable=False),
    # The closed-set RenewalFailureReason value on a failure, NULL on a renewal.
    Column("failure_reason", String, nullable=True),
    Column("recorded_at", UtcDateTime, nullable=False),
    CheckConstraint("kind IN ('renewed', 'failed')", name="ck_credential_renewal_outcomes_kind"),
    CheckConstraint(
        "failure_reason IS NULL OR failure_reason IN "
        "('renewer_unavailable', 'timed_out', 'vendor_refused', 'protocol_error')",
        name="ck_credential_renewal_outcomes_failure_reason",
    ),
    info={"scope": "host", "transfer": HOST_TRANSFER_APPEND, "owner": "external_usage"},
)

# --- Live session-context samples (the warn lane) ----------------------------
# Append-only, one row per successful sample of a running lease's session context.
# Observation only — the curve within an invocation, never a spawn gate.

context_samples = Table(
    "context_samples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False, index=True),
    Column("session_id", String, nullable=False),
    Column("harness_id", String, nullable=False),
    # The last main-chain turn's prompt size; NULL = attempted but unmeasurable.
    Column("context_tokens", Integer, nullable=True),
    Column("sampled_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "usage"},
)

# --- Execution observations (the harness's evidence of a lease's own execution) ---
# Append-only, one row per sample of a live lease's current execution. Evidence only renews
# liveness from the generation it was observed in; progress and liveness are separate clocks.
# Retention contract: see IWriteExecutionObservationRepository.prune_execution_observations.

execution_observations = Table(
    "execution_observations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("generation", Integer, nullable=False),  # the `lease_spawns` ordinal the sample asked about
    Column("observed_at", UtcDateTime, nullable=False),  # injected-clock stamp of the sample
    Column("liveness", String, nullable=False),  # ExecutionLiveness
    Column("activity", String, nullable=False),  # ExecutionActivity
    # When the harness produced its evidence, and its newest substantive progress — NULL = none seen.
    Column("evidence_at", UtcDateTime, nullable=True),
    Column("progress_at", UtcDateTime, nullable=True),
    Column("diagnostic", Text, nullable=False),
    # The progress anchor this row's no-progress warning fired on; NULL = the row warned nothing.
    Column("warned_anchor_at", UtcDateTime, nullable=True),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "execution_observations"},
)

Index("ix_execution_observations_lease_id_id", execution_observations.c.lease_id, execution_observations.c.id)

# --- Transcript segments (the segment ledger) ---------------
# Mutable, like `leases`, not append-only; keyed `(chunk_id, node_id, epoch, generation)`.

transcript_segments = Table(
    "transcript_segments",
    metadata,
    Column("segment_id", String, primary_key=True),  # seg_<ulid>
    Column("chunk_id", String, nullable=False),
    Column("node_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),  # this lease's spawn ordinal (1 = initial spawn)
    Column("lease_id", String, nullable=False),
    Column("session_id", String, nullable=False),
    Column("harness_id", String, nullable=False),
    Column("cursor", String, nullable=True),  # opaque TranscriptPosition.token; NULL = unread from the start
    Column("shipped_bytes", Integer, nullable=False),
    # Also this segment's next `turn_range_start` (wire key) — turn indices
    # are segment-relative and gapless, so the running count doubles as the next offset.
    Column("shipped_turns", Integer, nullable=False),
    # A static per-harness constant, not something reading is needed to learn — stamped with
    # the source seam's "never ran" sentinel at spawn, so a closure always has one to declare.
    Column("normalizer_version", String, nullable=False),
    Column("harness_version", String, nullable=True),
    # Frozen at segment open from `lease_context`'s own resolved pair — nullable
    # throughout, unset for a segment opened before this pair existed. NULL means unknown.
    Column("model", String, nullable=True),
    Column("effort", String, nullable=True),
    # The worker's working directory, frozen at the segment's open; nullable, no backfill.
    Column("spawn_cwd", String, nullable=True),
    # `truncated_reason` displays the WORST reason seen so far, by explicit severity;
    # `shipping_stopped_reason` is a separate field that latches on its first cause instead.
    Column("truncated_reason", String, nullable=True),  # NULL = no record ever shrunk
    # The severity `truncated_reason` was last set with — so the store can compare
    # without itself knowing what any reason string means.
    Column("truncated_reason_severity", Integer, nullable=True),
    Column("shipping_stopped_reason", String, nullable=True),  # NULL = still shipping
    # JSON array of subagent `agent_id`s already warned about on the fact lane.
    Column("sidechain_warned_agents", Text, nullable=True),  # NULL = none warned yet
    # JSON object, agent_id -> spawning `tool_use_id` — the cross-window
    # link handle; a sidecar read after its result scrolled away has no other parent.
    Column("agent_tool_use_ids", Text, nullable=True),  # NULL = none learned yet
    # JSON array of truncation `reason`s warned about — the warn-once latch,
    # independent of `truncated_reason`'s own worst-of display value.
    Column("truncated_reasons_warned", Text, nullable=True),  # NULL = none warned yet
    Column("supersedes", String, nullable=True),  # re-ship only: the segment this replaces
    Column("finalized_at", UtcDateTime, nullable=True),  # NULL = still open; set by step close
    Column("stamped_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "transcripts"},
)

# Every per-chunk read filters `chunk_id` and orders by `stamped_at, segment_id`;
# this composite index serves both, sort-free.
Index(
    "ix_transcript_segments_chunk_id_stamped_at_segment_id",
    transcript_segments.c.chunk_id,
    transcript_segments.c.stamped_at,
    transcript_segments.c.segment_id,
)

# --- Transcript outbound buffer (the lane's own store-and-forward) ------
# A second FIFO drain, its own sequence, structurally independent of `outbound_buffer`'s.

transcript_outbound_buffer = Table(
    "transcript_outbound_buffer",
    metadata,
    Column("seq", Integer, nullable=False, autoincrement=False),  # per-runner monotonic, own sequence
    Column("segment_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    # Mirrors the payload's own `final` flag, so ack-time keep-vs-delete needs no JSON read.
    Column("final", Boolean, nullable=False),
    # Two shapes, keyed by `final`: non-final is a TranscriptSegmentRecord's fields (minus
    # `seq`/`runner_id`); final is just `{"segment_id": ...}` — see `_enqueue_transcript_final`.
    Column("payload", Text, nullable=False),
    # The payload's UTF-8 byte length, written beside it, so sizing the backlog never reads a payload.
    Column("payload_bytes", Integer, nullable=False, server_default="0"),
    Column("created_at", UtcDateTime, nullable=False),
    # NULL = pending. An acked non-final row is deleted, never reaching this state; an
    # acked final row IS marked here — its continued presence is the exactly-once receipt.
    Column("acked_at", UtcDateTime, nullable=True),
    Column("runner_id", String, nullable=False),
    PrimaryKeyConstraint("runner_id", "seq", name="pk_transcript_outbound_buffer"),
    info={"scope": "runner", "owner": "transcripts"},
)

# --- Graph artifacts (the pinned mint's `artifacts:` declarations) ------
# Keyed `(graph_id, name)`: one immutable mint's rows, stored once however many leases pin it. No FK, no `graphs` table.

graph_artifacts = Table(
    "graph_artifacts",
    metadata,
    Column("graph_id", String, primary_key=True),
    Column("name", String, primary_key=True),
    Column("ordinal", Integer, nullable=False),  # authored `artifacts:` position — every read orders by it
    Column("kind", String, nullable=False),
    Column("content", Text, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_MERGE, "owner": "graph_artifacts"},
)

# --- Selftest results — latest-wins-per-harness_id (bzh:facts-not-status) ---

selftest_results = Table(
    "selftest_results",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("harness_id", String, nullable=False),
    Column("status", String, nullable=False),  # "passed" / "failed" — SelfTestStatus's terminal values
    Column("error", Text, nullable=True),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "selftest"},
)

# --- Provider-overload backoff facts --------------------------
# Append-only, one row per exit classified overloaded; `overload_resets` closes a streak on
# a later clean exit — mirrors `pause_parks`/`pause_park_resumes`'s own open/close pair.
# Deliberately unindexed — one environment's own local runner store stays small for that
# environment's lifetime (`tests/support/store_scan_allowlist.py`'s env-scoped-history reason), the
# same ground `usage_facts`/`nudge_facts` above lean on, not the #520 near-empty six's own.

overload_facts = Table(
    "overload_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("chunk_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("invocation_kind", String, nullable=False),  # "worker" | "judge"
    Column("invocation_identity", String, nullable=False),
    Column("streak_ordinal", Integer, nullable=False),
    Column("observed_at", UtcDateTime, nullable=False),
    Column("resume_after", UtcDateTime, nullable=True),  # NULL = a recorded fall-through
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "overload"},
)

overload_resets = Table(
    "overload_resets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("reset_at", UtcDateTime, nullable=False),
    Column("runner_id", String, nullable=False),
    info={"scope": "runner", "owner": "overload"},
)

# --- Host identity (who this host is at its hub) ------------------------------
# A singleton row: the hub-minted host id and its tenant, once the host is registered.

host_identity = Table(
    "host_identity",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("host_id", String, nullable=False),  # hub-minted
    Column("tenant_id", String, nullable=True),  # NULL until a hub that names it answers
    Column("registered_at", UtcDateTime, nullable=False),  # injected-clock stamp of the registration
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_identity"},
)

# --- Host settings (the host-level pass and session keys, one record per host) ---
# A fact about this host, never carried by a transfer: the destination's record stands. The one row serializes
# every write; its fixed key keeps a second row from being inserted beside it.

host_settings = Table(
    "host_settings",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("revision", Integer, nullable=False),  # 1 at the first write; +1 per committed write
    Column("updated_at", UtcDateTime, nullable=False),
    CheckConstraint("id = 1", name="ck_host_settings_singleton"),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)

host_setting_entries = Table(
    "host_setting_entries",
    metadata,
    Column("key", String, primary_key=True),  # the key's dotted path, as the registry spells it
    Column("value", Text, nullable=True),  # JSON: the key's whole value; null when at_default
    Column("at_default", Boolean, nullable=False),
    Column("revision", Integer, nullable=False),  # the host revision that last wrote it
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)

host_setting_changes = Table(  # append-only
    "host_setting_changes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("op", String, nullable=False),
    Column("door", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("apply_id", String, nullable=True),
    Column("diff", Text, nullable=False),  # JSON [{key, old, new}] for every key the write moved
    Column("record_kind", String, nullable=False),  # the host record's own rows are "host"
    Column("record_key", String, nullable=True),  # the record within its kind; null for the host record
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)

# --- Host outbound buffer (the host's own fact lane, per-host monotonic seq) ---
# Shaped as `outbound_buffer`; the hub de-duplicates it against a mark of its own, never a runner's.

host_outbound_buffer = Table(
    "host_outbound_buffer",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),  # per-host monotonic, never reused
    Column("kind", String, nullable=False),
    Column("payload", Text, nullable=False),  # the JSON body of the fact
    Column("created_at", UtcDateTime, nullable=False),
    Column("acked_at", UtcDateTime, nullable=True),  # NULL = pending; set when the hub acks the seq
    # A deleted tail row's rowid must never be reissued as a later `seq`; recorded `bzh:sql-portable`
    # exemption in blizzard-context:/standards/persistence.md.
    sqlite_autoincrement=True,
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_lane"},
)

# --- Host high-water seen (the last mark the hub answered on the host's lane) ---
# A singleton row: every buffered host fact at or below it has been applied.

host_high_water_seen = Table(
    "host_high_water_seen",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("seq", Integer, nullable=False),  # the greatest seq the hub answered as applied
    Column("updated_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_lane"},
)

# --- Host ingests (each runner this host took in from another store) -----------
# Append-only; a runner's newest row is the ingest a re-run resumes, keyed on the source and its liveness stamp.

host_ingests = Table(
    "host_ingests",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),  # the runner ingested; a host row, not a runner-scoped one
    Column("source", String, nullable=False),  # the resolved source the rows were copied from
    Column("source_alive_at", UtcDateTime, nullable=True),  # the source's last liveness stamp; NULL if it never ticked
    Column("ingested_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_ingest"},
)

# --- Runner hub tokens (each runner's hub bearer token, sealed under the host's key) ---
# A host row keyed by runner id: it outlives the runner's identity row.

runner_hub_tokens = Table(
    "runner_hub_tokens",
    metadata,
    Column("runner_id", String, primary_key=True),
    Column("ciphertext", Text, nullable=False),  # base64 AES-256-GCM output
    Column("nonce", Text, nullable=False),  # base64 96-bit nonce, fresh per write
    Column("key_id", String, nullable=False),  # the host-key generation that sealed it
    Column("revision", Integer, nullable=False),  # bound into the seal; moves on every replacement
    Column("updated_at", UtcDateTime, nullable=False),  # injected-clock stamp of the last write
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "hub_tokens"},
)

# --- Hosted runners (the runners this host holds, and how each came and went) -------
# A host row per runner the host ever held, and its append-only facts: the runner is the host's while its newest fact
# is not ``retired``. Ingest writes the destination's own rows, so neither is carried.

hosted_runners = Table(
    "hosted_runners",
    metadata,
    Column("runner_id", String, primary_key=True),
    Column("added_at", UtcDateTime, nullable=False),  # injected-clock stamp of its first `added` fact
    Column("added_by", String, nullable=False),  # the actor of that fact
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "hosted_runners"},
)

hosted_runner_facts = Table(
    "hosted_runner_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("op", String, nullable=False),  # "added" | "retired"
    Column("actor", String, nullable=False),
    Column("door", String, nullable=False),  # seed | cli | page | api | apply | hub
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "hosted_runners"},
)
Index("ix_hosted_runner_facts_runner_id_id", hosted_runner_facts.c.runner_id, hosted_runner_facts.c.id)

# --- Host workspaces and subscriptions (configured records, seeded once from the host file) ---
# A row per record ever held, never deleted, retired while its newest append-only fact is ``retired``.

host_workspaces = Table(
    "host_workspaces",
    metadata,
    Column("workspace_id", String, primary_key=True),  # immutable
    Column("revision", Integer, nullable=False),  # 1 at the create or seed; +1 per committed write
    Column("settings", Text, nullable=False),  # JSON: every [[workspace]] key but id
    Column("created_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)

host_workspace_facts = Table(
    "host_workspace_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("workspace_id", String, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("op", String, nullable=False),  # "retired" | "enabled"
    Column("actor", String, nullable=False),
    Column("door", String, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)
Index("ix_host_workspace_facts_workspace_id_id", host_workspace_facts.c.workspace_id, host_workspace_facts.c.id)

host_subscriptions = Table(
    "host_subscriptions",
    metadata,
    Column("slug", String, primary_key=True),  # immutable
    Column("provider", String, nullable=False),  # immutable
    Column("revision", Integer, nullable=False),  # 1 at the create or seed; +1 per committed write
    Column("settings", Text, nullable=False),  # JSON: every [[subscription]] key but slug and provider
    Column("created_at", UtcDateTime, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)

host_subscription_facts = Table(
    "host_subscription_facts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slug", String, nullable=False),
    Column("recorded_at", UtcDateTime, nullable=False),
    Column("op", String, nullable=False),  # "retired" | "enabled"
    Column("actor", String, nullable=False),
    Column("door", String, nullable=False),
    info={"scope": "host", "transfer": HOST_TRANSFER_NONE, "owner": "host_settings"},
)
Index("ix_host_subscription_facts_slug_id", host_subscription_facts.c.slug, host_subscription_facts.c.id)

# --- Usage-limit marks and floor clears (the floor's facts) --------------------
# Append-only; a floor derives from its key's newest mark and newest clear. Host rows per slug, runner rows per runner.

subscription_usage_limits = Table(
    "subscription_usage_limits",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slug", String, nullable=False),
    Column("marked_at", UtcDateTime, nullable=False),
    Column("resets_at", UtcDateTime, nullable=True),  # the reset the harness named; NULL if it named none
    Column("window", String, nullable=True),  # the sampled window the limit fell in; NULL if no sample placed it
    Column("window_resets_at", UtcDateTime, nullable=True),  # that window's reset, as sampled
    Column("harness_id", String, nullable=False),
    Column("detail", Text, nullable=False),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("invocation_kind", String, nullable=False),  # "worker" or "judge"
    UniqueConstraint(
        "lease_id", "epoch", "generation", "invocation_kind", name="uq_subscription_usage_limits_invocation"
    ),
    CheckConstraint("invocation_kind IN ('worker', 'judge')", name="ck_subscription_usage_limits_invocation_kind"),
    info={"scope": "host", "transfer": HOST_TRANSFER_APPEND, "owner": "host_usage_limits"},
)

Index(
    "ix_subscription_usage_limits_slug_marked_at",
    subscription_usage_limits.c.slug,
    subscription_usage_limits.c.marked_at,
)

runner_usage_limits = Table(
    "runner_usage_limits",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),
    Column("marked_at", UtcDateTime, nullable=False),
    Column("resets_at", UtcDateTime, nullable=True),
    Column("window", String, nullable=True),
    Column("window_resets_at", UtcDateTime, nullable=True),
    Column("harness_id", String, nullable=False),
    Column("detail", Text, nullable=False),
    Column("lease_id", String, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("invocation_kind", String, nullable=False),
    UniqueConstraint(
        "runner_id", "lease_id", "epoch", "generation", "invocation_kind", name="uq_runner_usage_limits_invocation"
    ),
    CheckConstraint("invocation_kind IN ('worker', 'judge')", name="ck_runner_usage_limits_invocation_kind"),
    info={"scope": "runner", "owner": "usage_limits"},
)

Index("ix_runner_usage_limits_runner_id_marked_at", runner_usage_limits.c.runner_id, runner_usage_limits.c.marked_at)

subscription_floor_clears = Table(
    "subscription_floor_clears",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slug", String, nullable=False),
    Column("cleared_at", UtcDateTime, nullable=False),
    Column("by", String, nullable=False),  # who opened the floor by hand
    info={"scope": "host", "transfer": HOST_TRANSFER_APPEND, "owner": "host_usage_limits"},
)

Index(
    "ix_subscription_floor_clears_slug_cleared_at",
    subscription_floor_clears.c.slug,
    subscription_floor_clears.c.cleared_at,
)

runner_floor_clears = Table(
    "runner_floor_clears",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("runner_id", String, nullable=False),
    Column("cleared_at", UtcDateTime, nullable=False),
    Column("by", String, nullable=False),
    info={"scope": "runner", "owner": "usage_limits"},
)

Index("ix_runner_floor_clears_runner_id_cleared_at", runner_floor_clears.c.runner_id, runner_floor_clears.c.cleared_at)
