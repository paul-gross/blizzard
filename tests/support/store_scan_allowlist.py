"""Store-read-index gate allow-list.

``ROW_THRESHOLD`` bounds what a "deliberately unindexed" table's declared row bound may claim — an entry above it
fails the gate's own hygiene check, not a measured runtime fact (sqlite's plan is row-count-independent without
``ANALYZE``). ``RUNNER_ALLOWED_SCANS`` leans on the runner's own store being per-environment (small by lifetime);
``HUB_ALLOWED_SCANS`` cannot — the hub's store is shared fleet-wide, so each entry names its own bounded reason."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.hub.auth.hub_admins import IReadHubAdminRepository
from winter_fleet.hub.auth.invitations import IReadInvitationRepository
from winter_fleet.hub.auth.memberships import IReadMembershipRepository
from winter_fleet.hub.domain.cadence.ports import IReadCadenceCorpus
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.escalations import IReadChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository, IReadWorkRefsCorpus
from winter_fleet.hub.domain.config.carry_over import IReadConfigImports
from winter_fleet.hub.domain.config.changes import IReadConfigChanges
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowLinesCorpus, IReadFlowViews
from winter_fleet.hub.domain.garden.findings.model import IReadFindingRepository
from winter_fleet.hub.domain.garden.findings.trend import IReadGardenTrendRepository
from winter_fleet.hub.domain.garden.proposals.model import IReadGardenProposalRepository
from winter_fleet.hub.domain.graph.model import IReadNodeExecutors
from winter_fleet.hub.domain.observability.analytics.derivation import IReadDerivationCorpus
from winter_fleet.hub.domain.observability.analytics.events import IReadTranscriptEvents
from winter_fleet.hub.domain.observability.analytics.operational import IReadOperationalAnalytics
from winter_fleet.hub.domain.observability.analytics.queries import IReadAnalyticsEventQueries
from winter_fleet.hub.domain.observability.forge_status import IReadAnnotatedSources
from winter_fleet.hub.domain.observability.hub_events import IReadHubEventLog
from winter_fleet.hub.domain.observability.tracing.repository import IReadTraceStatus, IReadTraceSteps
from winter_fleet.hub.domain.tenancy.administration import IReadTenantDirectory
from winter_fleet.hub.domain.work_items.closure import IReadCloseIntentCorpus
from winter_fleet.hub.open_tenants import IReadOpenTenants
from winter_fleet.hub.settings.model import IReadHubSettingsAdmin
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository
from winter_fleet.runner.host_records.ports import IReadHostRecordRepository
from winter_fleet.runner.hosting.ports import IReadHostedRunnerRepository, IReadRunnerNames
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository
from winter_fleet.runner.hub.sealed_tokens import IReadHubTokenRepository
from winter_fleet.runner.leases.chunk_hold import IReadChunkHolds
from winter_fleet.runner.settings.ports import IReadHostPassSnapshot, IReadHostSettings, IReadRunnerSettings
from winter_fleet.runner.tracing.repository import IReadLeaseTraceCursor
from winter_fleet.runner.transcripts.ledger import IReadTranscriptLedgerRepository

#: The ceiling an allow-list entry's declared row bound must never exceed.
ROW_THRESHOLD = 200


@dataclass(frozen=True)
class TableWideAllowance:
    """A table that is small everywhere it is scanned — allowed for every read that
    scans it, not just one."""

    table: str
    row_bound: int
    reason: str


@dataclass(frozen=True)
class MethodScopedAllowance:
    """A deliberate whole-table read of a table that is otherwise properly indexed for
    its OTHER access patterns — allowed only for the one read that bypasses the index,
    never widened to the whole table, so a future per-key read added against the same
    table stays held to using the real index."""

    protocol: type
    method: str
    table: str
    row_bound: int
    reason: str


@dataclass(frozen=True)
class IndexWalkAllowance:
    """A read that walks a table through a named index by design: a search on the tenant prefix alone
    (``SEARCH t USING INDEX ix (tenant_id=?)``) or an ordered walk of the whole index (``SCAN t USING INDEX ix``).
    Allowed only for the one read and only for those plans — never a bare scan or an automatic index — and it
    declares no row bound: the walk is the read's own shape (a snapshot, an aggregate, a newest-row probe), not a
    claim that the table stays small, so a per-id read added against the same tables stays held to a real lookup."""

    protocol: type
    method: str
    tables: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class RowidPageAllowance:
    """A limited first page in rowid order, whose cursor pages seek the integer primary key."""

    protocol: type
    method: str
    table: str
    reason: str


def walks_a_named_index(detail: str) -> bool:
    """Whether a plan row reads its table through a real named index — the only offense an
    :class:`IndexWalkAllowance` covers."""
    return " USING " in detail and "AUTOMATIC" not in detail


Allowance = TableWideAllowance | MethodScopedAllowance | IndexWalkAllowance | RowidPageAllowance


# --- why a read walks a named index by design ---------------------------------------------------------------------

# A board, status, or sweep read whose point is every live chunk of the tenant (or, hub-scoped, of every open tenant).
_TENANT_SNAPSHOT_REASON = (
    "a whole-tenant snapshot by design (the board, `hub status`, a sweep's working set): it reads every live chunk "
    "and the facts that decide its state, decision closure included, in one bounded query per table rather than one "
    "lookup per chunk — no id narrows a read whose subject is the whole tenant."
)

# A change signature: count/max over the same tables the snapshot reads, polled to skip an unchanged rebuild.
_SIGNATURE_REASON = (
    "a change signature — counts and maxima over every table the work-refs snapshot reads, polled so an unchanged "
    "snapshot is not rebuilt; an aggregate over the whole tenant (hub-scoped: every open tenant) has no id to seek."
)

# ChunkDecisionsStore._not_closed_clause correlates a NOT EXISTS on decision_id, which no index leads with.
_DECISION_CLOSURE_REASON = (
    "ChunkDecisionsStore._not_closed_clause correlates a NOT EXISTS against this table on decision_id, which no index "
    "on it leads with after tenant_id (its indexes serve chunk_id/epoch and recorded_at reads), so each probed "
    "decision walks the tenant's rows here; decisions are gate-paced, a small share of chunk traffic."
)

# An analytics aggregate whose subject is the tenant's whole history or a time window.
_ANALYTICS_REASON = (
    "an analytics aggregate over the tenant's whole history, or a time window no index leads with — the surface's "
    "answer is a tenant-wide total, so the read is a walk by design."
)

# The transcript-event derivation sweep's candidacy and markers reads.
_DERIVATION_SWEEP_REASON = (
    "the transcript-event derivation sweep reads every segment and derivation marker of the tenant (hub-scoped: of "
    "every open tenant, or of each tenant the read is narrowed to) to find what is not yet derived — a corpus pass, "
    "not a per-chunk lookup."
)

# The tenant's flows: one per branch any of its chunks has landed on.
_TENANT_FLOWS_REASON = (
    "the tenant's every flow, by design — the board's Delivery page and `blizzard hub flow list` show each branch the "
    "tenant lands on; a flow is one per repository branch, so the walk is bounded by the tenant's repositories and "
    "their base branches, never by its chunks or its facts."
)

# The cadence sweep's corpus: which open tenants hold a cadence still live.
_CADENCE_CORPUS_REASON = (
    "the cadence sweep's corpus read — every open tenant's cadence lifecycle facts, grouped to each cadence's newest, "
    "to name the tenants holding a live cadence; no id narrows a read whose subject is every tenant, and the facts are "
    "bounded by the fleet's cadences and their operator-paced retire and enable history."
)

# `ORDER BY ... DESC LIMIT 1` along the index's own order — the plan text cannot show the LIMIT.
_NEWEST_ROW_REASON = (
    "a newest-row probe — `ORDER BY ... DESC LIMIT 1` along the walked index's own order, so it stops at the first "
    "matching row; the plan text cannot show the LIMIT."
)

# A keyset-paged or newest-first listing, capped by its page size.
_PAGED_LISTING_REASON = (
    "a paged listing walking the index in its own order and stopping at the page's `limit`; the optional filters "
    "narrow inside the walk."
)

# The runner's transcript pump reads the open segments of its own local store.
_OPEN_SEGMENTS_REASON = (
    "the transcript pump's open-segment read walks one environment's local segments in key order to find the ones "
    "still open — bounded by that environment's own session history."
)

# The legacy-config import runs once per hub, offline, by an operator — never on a serving path.
_ONE_SHOT_IMPORT_REASON = (
    "read only by `winter-fleet hub config import-legacy`, an offline verb an operator runs once per hub."
)

# Points at the "Deliberately unindexed" comment near `asks` in src/winter_fleet/runner/store/schema.py (`bzh:one-prose-home`).
_SCHEMA_520_REASON = (
    "schema.py's own 'Deliberately unindexed (issue #520)' comment beside `asks`: "
    "near-empty by design, so a scan beats an index's upkeep."
)

# Every table below is one runner's own local, per-environment store — small for that environment's own lifetime.
_ENV_SCOPED_HISTORY_REASON = (
    "one feature environment's own local runner store (a fresh one per `winter ws init`, "
    "never shared fleet-wide) — even this table's full history across that one "
    "environment's development lifetime stays well under the threshold."
)

# Every table below records a rare, human/operator-triggered event — sparse by the event's own nature.
_RARE_OPERATOR_EVENT_REASON = (
    "a rare human/operator-triggered event (pause, takeover, requeue, restart, or a "
    "hub-resolved escalation) — sparse by the event's own nature, not by retention."
)

RUNNER_ALLOWED_SCANS: list[Allowance] = [
    # Recovery must discover every unfinished intent, including chunks without an active lease.
    *[
        MethodScopedAllowance(
            IReadBindingRecoveryRepository, "pending_intent_chunks", table, 200, _ENV_SCOPED_HISTORY_REASON
        )
        for table in ("binding_release_intents", "binding_recoveries")
    ],
    # A decision under the runner's lock reads whether the chunk's binding recovery is unfinished.
    MethodScopedAllowance(IReadChunkHolds, "hold_facts", "binding_recoveries", 200, _ENV_SCOPED_HISTORY_REASON),
    # A settings snapshot reads the finite key vocabulary; provenance joins those keys to their changes.
    *[
        MethodScopedAllowance(
            IReadRunnerSettings,
            method,
            "runner_setting_entries",
            200,
            "settings snapshots read the runner's finite set of authored keys",
        )
        for method in ("snapshot", "snapshot_with_provenance", "provenance")
    ],
    *[
        MethodScopedAllowance(IReadRunnerSettings, method, "runner_setting_changes", 200, _RARE_OPERATOR_EVENT_REASON)
        for method in ("snapshot_with_provenance", "provenance", "changes")
    ],
    # The host record: the same finite key vocabulary, and its rare operator-written change rows.
    *[
        MethodScopedAllowance(
            IReadHostSettings,
            method,
            "host_setting_entries",
            50,
            "host settings snapshots read the host's finite set of pass and session keys",
        )
        for method in ("snapshot", "snapshot_with_provenance")
    ],
    *[
        MethodScopedAllowance(IReadHostSettings, method, "host_setting_changes", 200, _RARE_OPERATOR_EVENT_REASON)
        for method in ("snapshot_with_provenance", "changes")
    ],
    # The host-pass snapshot: the finite host key vocabulary, and every workspace and subscription record the host ever
    # held, read whole because a pass resolves from all of them.
    MethodScopedAllowance(
        IReadHostPassSnapshot,
        "snapshot",
        "host_setting_entries",
        50,
        "host settings snapshots read the host's finite set of pass and session keys",
    ),
    *[
        MethodScopedAllowance(
            IReadHostPassSnapshot,
            method,
            table,
            200,
            "the host holds one row per workspace and subscription it ever declared, a handful by lifetime",
        )
        for method in ("snapshot", "records")
        for table in ("host_workspaces", "host_subscriptions")
    ],
    # The sealed hub tokens: one row per runner the host holds a token for, read whole to list key ids and holders.
    *[
        MethodScopedAllowance(
            IReadHubTokenRepository,
            method,
            "runner_hub_tokens",
            50,
            "the host holds one sealed-token row per runner identity, a handful by lifetime",
        )
        for method in ("key_ids", "held_runner_ids")
    ],
    # The hosted runners: one row per runner the host has ever held, and a handful of facts each, read whole to list
    # them and derive each one's state from its newest fact.
    *[
        MethodScopedAllowance(
            IReadHostedRunnerRepository,
            method,
            table,
            200,
            "the host holds one hosted row per runner it ever held and a handful of facts each, a handful by lifetime",
        )
        for method, table in (
            ("hosted_runner_ids", "hosted_runners"),
            ("roster", "hosted_runners"),
            ("active", "hosted_runners"),
            ("retired", "hosted_runners"),
            ("all_hosted", "hosted_runners"),
            ("all_hosted", "hosted_runner_facts"),
        )
    ],
    # Which runners the identity rows name, and what each is called: every runner's rows, read at once by design.
    *[
        MethodScopedAllowance(
            protocol,
            method,
            table,
            200,
            "one identity row and a finite set of authored keys per runner the host ever held, a handful by lifetime",
        )
        for protocol, method, table in (
            (IReadRunnerNames, "named_runners", "runner_identity"),
            (IReadRunnerNames, "recorded_names", "runner_identity"),
            (IReadRunnerNames, "recorded_names", "runner_setting_entries"),
            (IReadHostRoster, "read", "runner_identity"),
            (IReadHostRoster, "read", "runner_setting_entries"),
        )
    ],
    # The roster composes the hosted-runner reads above, whole for the same reason.
    *[
        MethodScopedAllowance(
            IReadHostRoster,
            "read",
            table,
            200,
            "the host holds one hosted row per runner it ever held and a handful of facts each, a handful by lifetime",
        )
        for table in ("hosted_runners", "hosted_runner_facts")
    ],
    # The host's subscription records — the census reads them — one row per record it ever held, read whole to list them.
    MethodScopedAllowance(
        IReadHostRecordRepository,
        "records",
        "host_subscriptions",
        200,
        "the host holds one row per subscription it ever declared, a handful by lifetime",
    ),
    # --- the named six (src/winter_fleet/runner/store/schema.py, beside `asks`) --------------------------------
    TableWideAllowance("asks", 50, _SCHEMA_520_REASON),
    TableWideAllowance("park_facts", 50, _SCHEMA_520_REASON),
    TableWideAllowance("park_resumes", 50, _SCHEMA_520_REASON),
    TableWideAllowance("check_results", 50, _SCHEMA_520_REASON),
    TableWideAllowance("checks_ran", 50, _SCHEMA_520_REASON),
    TableWideAllowance("in_flight_elicitations", 50, _SCHEMA_520_REASON),
    # --- one environment's own local history ------------------------------------------
    TableWideAllowance("leases", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("lease_context", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("lease_closures", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("lease_spawns", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("usage_facts", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("git_commit_declarations", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("session_preamble_facts", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("session_ends", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("env_bindings", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("nudge_facts", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("selftest_results", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("overload_facts", 200, _ENV_SCOPED_HISTORY_REASON),
    TableWideAllowance("overload_resets", 200, _ENV_SCOPED_HISTORY_REASON),
    # --- rare operator-triggered events -------------------------------------------------
    TableWideAllowance("resume_intents", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("resume_clears", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("takeovers", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("takeover_ends", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("requeues", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("escalation_closures", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("pause_parks", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("pause_park_resumes", 50, _RARE_OPERATOR_EVENT_REASON),
    TableWideAllowance("local_pause_facts", 50, _RARE_OPERATOR_EVENT_REASON),
    # --- a singleton --------------------------------------------------------------------
    TableWideAllowance(
        "host_identity",
        1,
        "the host's registration row — a singleton the registered host records once, so an existence probe reads at most one row.",
    ),
    TableWideAllowance(
        "host_outbound_buffer",
        100,
        "the host lane's own store-and-forward buffer — the drain keeps it near-empty in healthy operation, the "
        "same smallness the transcript lane's buffer leans on.",
    ),
    TableWideAllowance(
        "host_ingests",
        50,
        "one row per runner the host ever took in from another store — an operator verb's rare record, read only by "
        "the next ingest.",
    ),
    TableWideAllowance(
        "host_high_water_seen",
        1,
        "the host lane's high-water singleton — one row, so a probe reads at most one.",
    ),
    # --- the transcript lane's own pending-delivery buffer ------------------------------
    TableWideAllowance(
        "transcript_outbound_buffer",
        100,
        "the transcript pump's own store-and-forward buffer (D3) — no dedicated index "
        "(unlike `outbound_buffer`'s `ix_outbound_buffer_acked_at_seq`), but the drain "
        "keeps it near-empty in healthy operation, the same smallness the #520 six lean on.",
    ),
    # --- deliberate whole-table reads of otherwise-indexed tables -----------------------
    MethodScopedAllowance(
        IReadTranscriptLedgerRepository,
        "transcript_backfill_leases",
        "transcript_segments",
        200,
        "the backfill's own correlated EXISTS keys on session_id, not the chunk_id/"
        "stamped_at/segment_id ix_transcript_segments_chunk_id_stamped_at_segment_id "
        "every OTHER transcript_segments read hits — a one-time sweep (blizzard#250), "
        "bounded by one environment's own session history.",
    ),
    MethodScopedAllowance(
        IReadOutboundRepository,
        "submission_buffered",
        "outbound_buffer",
        200,
        "the declaration admission's one probe for a lease's submission row — `ix_outbound_buffer_acked_at_seq` keys on "
        "acked_at, which an acked-or-not probe by lease cannot use; it runs once per worker declaration against the "
        "runner's own seven-day buffer, which the drain keeps small.",
    ),  # --- named-index walks by design ----------------------------------------------------
    IndexWalkAllowance(IReadLeaseTraceCursor, "newest_export_cursor", ("trace_cursor",), _NEWEST_ROW_REASON),
    IndexWalkAllowance(IReadLeaseTraceCursor, "newest_trace_cursor", ("trace_cursor",), _NEWEST_ROW_REASON),
    IndexWalkAllowance(IReadLeaseTraceCursor, "newest_trace_latch", ("trace_export_latch",), _NEWEST_ROW_REASON),
    IndexWalkAllowance(
        IReadTranscriptLedgerRepository, "open_transcript_segments", ("transcript_segments",), _OPEN_SEGMENTS_REASON
    ),
    IndexWalkAllowance(
        IReadTranscriptLedgerRepository,
        "open_transcript_segments_for_lease",
        ("transcript_segments",),
        _OPEN_SEGMENTS_REASON,
    ),
]

# The hub's store is shared fleet-wide, unlike the runner's own per-environment store (module docstring above) —
# populated empirically: each entry below names the specific, bounded reason its scan is genuinely small or rare.

# ChunkFactsStore.load_all_facts/load_live_statuses (#374) read this way by design.
_FLEET_SNAPSHOT_REASON = (
    "ChunkFactsStore.load_all_facts/load_live_statuses (issue #374) read one "
    "bounded query per fact table across the WHOLE "
    "store by design — the method's entire point is a fleet-wide snapshot, not a "
    "per-chunk lookup, so no chunk_id index applies."
)

# chunk_deleted/chunk_grouped carry no chunk_id index — every per-chunk tombstone check scans them.
_TOMBSTONE_NO_KEY_INDEX_REASON = (
    "chunk_deleted/chunk_grouped carry no chunk_id index (only their own activity-feed "
    "deleted_at/id and grouped_at/id pairs) — every per-chunk tombstone check scans them, "
    "on top of being read fleet-wide by the #374 snapshot methods above; deletions/merges "
    "are rare relative to the fleet's own chunk volume."
)

# Every table below holds an operator-created fleet entity, bounded by entity count, not chunk/work-item volume.
_FLEET_CONFIG_REASON = (
    "an operator-created fleet entity (registered runner, scope, secret, work source, routine, cadence, urgency, "
    "graph, hub user) or an auth event about one — bounded by how many of those entities exist "
    "across the whole fleet's lifetime, not by chunk/work-item volume."
)

# A declared singleton (superuser_bootstrap).
_SINGLETON_REASON = "a declared singleton (superuser_bootstrap) — at most one live row plus a short history."

# The hub's tenant deletion facts (tenant_deletions), read for the deletions still underway.
_TENANT_DELETIONS_REASON = (
    "one fact per tenant the hub ever deleted, read whole by the tenant-teardown sweep for the deletions still "
    "underway — bounded by the tenants hub administrators created, never by a tenant's own volume."
)

# The tenant's settings: one row per tenant, read by its tenant-led unique key.
_TENANT_SETTINGS_REASON = (
    "the tenant's settings — one row per tenant, read by the tenant-led unique key, so a read touches the one row."
)

HUB_ALLOWED_SCANS: list[Allowance] = [
    MethodScopedAllowance(
        IReadHubSettingsAdmin,
        "view",
        "hub_setting_entries",
        200,
        "the hub settings view reads every setting; the registry bounds the number of keys, not fleet traffic.",
    ),
    RowidPageAllowance(
        IReadHubSettingsAdmin,
        "changes",
        "hub_setting_changes",
        "the first page walks the revision integer primary key in descending order and stops at limit + 1; "
        "subsequent pages seek that key. The page plan and limit are pinned by the store component test.",
    ),
    # --- the one-shot legacy-config import ----------------------------------------------
    TableWideAllowance("config_import_facts", 50, _RARE_OPERATOR_EVENT_REASON),
    # --- the derivation sweep's corpus read of every open tenant's markers ----------
    MethodScopedAllowance(
        IReadDerivationCorpus,
        "candidacy",
        "transcript_event_derivations",
        200,
        "the derivation sweep's whole-corpus read with no tenant subset (None): every open tenant's markers for one "
        "extractor_version, read together; no tenant-led key narrows a read across every tenant, and none leads with "
        "extractor_version.",
    ),
    # --- fleet-wide-by-design snapshot reads ------------------------------
    TableWideAllowance("chunk_work_refs", 200, _FLEET_SNAPSHOT_REASON),
    # --- tombstones with no chunk_id index ----------------------------------------------
    TableWideAllowance("chunk_deleted", 200, _TOMBSTONE_NO_KEY_INDEX_REASON),
    TableWideAllowance("chunk_grouped", 200, _TOMBSTONE_NO_KEY_INDEX_REASON),
    # --- operator-created fleet entities, bounded by entity count not chunk volume -----
    TableWideAllowance("users", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("auth_facts", 200, _FLEET_CONFIG_REASON),
    # --- singletons/near-singletons ------------------------------------------------------
    TableWideAllowance("superuser_bootstrap", 50, _SINGLETON_REASON),
    TableWideAllowance("tenant_deletions", 200, _TENANT_DELETIONS_REASON),
    TableWideAllowance("tenant_settings", 50, _TENANT_SETTINGS_REASON),
    # --- operator-created fleet entities and their lifecycle facts --------------------
    TableWideAllowance("credential_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("credentials", 200, _FLEET_CONFIG_REASON),
    MethodScopedAllowance(
        IReadCredentialRepository,
        "held_slugs",
        "credential_former_slugs",
        200,
        "the slug rule of a credential an old secret field creates reads every slug the tenant's credentials held — "
        "the primary key is (tenant_id, slug), which a read of them all searches by tenant; bounded by the tenant's "
        "operator-created credentials and their renames.",
    ),
    TableWideAllowance("forge_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("forges", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("graph_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("graph_policy_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("graphs", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("host_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("hosts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("identities", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("projects", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("repositories", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("repository_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("cadences", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("urgencies", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("urgency_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("urgency_positions", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("routine_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("routine_scopes", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("routines", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("runner_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("runner_local_pause_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("runner_pause_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("runner_registrations", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("scope_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("scopes", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("secret_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("secrets", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("work_source_lifecycle_facts", 200, _FLEET_CONFIG_REASON),
    TableWideAllowance("work_sources", 200, _FLEET_CONFIG_REASON),
    MethodScopedAllowance(
        IReadInvitationRepository,
        "list",
        "invitations",
        200,
        "every invitation one tenant has issued, read whole on its tenant key — the tenant's invitation list is what "
        "`invite list` shows, bounded by the invitations its admins hand out; a lookup by id or token uses its own key.",
    ),
    MethodScopedAllowance(
        IReadNodeExecutors,
        "executors_by_node_name",
        "graph_nodes",
        200,
        "every node of one tenant's non-retired graphs, read whole on its tenant key — the executor census a registry "
        "read classifies a runner's gates against; bounded by the tenant's graph definitions, never its chunk volume.",
    ),
    # --- named-index walks by design ----------------------------------------------------
    IndexWalkAllowance(IReadAnalyticsEventQueries, "counts_by_agent_type", ("transcript_events",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadAnalyticsEventQueries, "counts_by_node", ("transcript_events",), _ANALYTICS_REASON),
    IndexWalkAllowance(
        IReadMembershipRepository,
        "members",
        ("membership_facts",),
        "every membership fact one tenant holds, each reduced to its user's newest — the tenant's member list, "
        "bounded by the people it grants.",
    ),
    IndexWalkAllowance(
        IReadMembershipRepository,
        "admin_count",
        ("membership_facts",),
        "every membership fact one tenant holds, counted where its user's newest grants admin — an aggregate "
        "over the tenant's member list.",
    ),
    IndexWalkAllowance(
        IReadMembershipRepository,
        "only_tenant",
        ("tenants",),
        "reads at most two tenants to tell whether the hub holds exactly one — a LIMIT 2 read of the key index's "
        "first entries, never a walk of it, whatever the tenant count.",
    ),
    MethodScopedAllowance(
        IReadOpenTenants,
        "open_tenants",
        "tenants",
        200,
        "every open tenant's name, read once into memory and again only when the tenant set changes — the hub's open "
        "tenant set, bounded by the tenants its administrators create.",
    ),
    IndexWalkAllowance(
        IReadTenantDirectory,
        "list_tenants",
        ("tenants", "tenant_deletions"),
        "every tenant the hub holds, walked down its key in creation order, each probed once for a deletion fact by "
        "the tenant's own id — the hub administrator's list of tenants, bounded by the tenants they created.",
    ),
    IndexWalkAllowance(
        IReadHubEventLog,
        "recent",
        ("hub_event_log",),
        "the newest page of the hub's own event log, walked down ix_hub_event_log_recorded_at from its newest end "
        "and stopped at the page's limit — a newest-rows read, never a walk of the whole log.",
    ),
    IndexWalkAllowance(
        IReadHubAdminRepository,
        "holders",
        ("hub_admin_facts",),
        "every hub-administrator fact, each reduced to its user's newest — the hub's administrators, read whole "
        "and bounded by the grants and revocations of a role a handful of people hold.",
    ),
    IndexWalkAllowance(
        IReadAnnotatedSources,
        "annotated_sources",
        ("forge_annotation_facts",),
        "every source this tenant counts as annotated, read whole by the departure sweep — one row per annotated "
        "work-source item, bounded by the open work the tenant's forges carry.",
    ),
    IndexWalkAllowance(
        IReadChunkDecisionsRepository,
        "decision_for_chunk",
        ("chunk_migrations", "chunk_restarts", "escalations", "transitions"),
        _DECISION_CLOSURE_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkDecisionsRepository,
        "find_decision",
        ("chunk_migrations", "chunk_restarts", "escalations", "transitions"),
        _DECISION_CLOSURE_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkDecisionsRepository,
        "get_decision",
        ("chunk_migrations", "chunk_restarts", "escalations", "transitions"),
        _DECISION_CLOSURE_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkDecisionsRepository,
        "list_open_decisions",
        ("chunk_migrations", "chunk_restarts", "decisions", "escalations", "transitions"),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkDecisionsRepository,
        "live_decisions_for",
        ("chunk_migrations", "chunk_restarts", "escalations", "transitions"),
        _DECISION_CLOSURE_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkDeliveryRepository, "count_landed_since", ("delivery_repo_landed",), _ANALYTICS_REASON
    ),
    IndexWalkAllowance(
        IReadChunkDeliveryRepository, "count_landed_since_for", ("delivery_repo_landed",), _ANALYTICS_REASON
    ),
    IndexWalkAllowance(
        IReadChunkDeliveryRepository,
        "pending_close_intents",
        ("close_intent_attempts", "close_intents"),
        "every pending close intent of the tenant with its attempts, aggregated in one grouped pass over the "
        "tenant's attempts rather than one query per intent — the delivery sweep reads every pending intent anyway.",
    ),
    IndexWalkAllowance(
        IReadChunkDependenciesRepository, "list_standing_edges", ("chunk_dependencies",), _TENANT_SNAPSHOT_REASON
    ),
    IndexWalkAllowance(
        IReadChunkDependenciesRepository,
        "standing_edges_for",
        ("chunk_dependencies",),
        "an OR of two equalities (dependent or prerequisite) that SQLite plans as one walk of the tenant's "
        "dependency edges; standing edges are declared by operators and routines, not minted per chunk.",
    ),
    IndexWalkAllowance(IReadChunkEscalationsRepository, "escalation_candidates", ("chunks",), _TENANT_SNAPSHOT_REASON),
    IndexWalkAllowance(IReadChunkEventsRepository, "list_events", ("event_log",), _PAGED_LISTING_REASON),
    IndexWalkAllowance(
        IReadChunkFactsRepository,
        "load_all_facts",
        (
            "chunk_bounces",
            "chunk_completed",
            "chunk_demoted",
            "chunk_migrations",
            "chunk_pause_facts",
            "chunk_promoted",
            "chunk_restarts",
            "chunk_stopped",
            "chunks",
            "decision_resolutions",
            "decisions",
            "delivery_landed",
            "delivery_repo_landed",
            "epoch_owners",
            "escalations",
            "hub_node_poll",
            "lease_facts",
            "questions",
            "requeues",
            "route_created",
            "route_released",
            "route_token_minted",
            "transitions",
            "usage_facts",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkFactsRepository,
        "delivering_chunk_ids",
        ("chunks",),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkFactsRepository,
        "load_live_statuses",
        (
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkFactsRepository,
        "status_counts",
        (
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkFactsRepository,
        "done_since_count",
        (
            "chunk_completed",
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkQuestionsRepository,
        "get_question",
        ("answer_deliveries",),
        "the newest delivery per question is a grouped subquery over the tenant's answer deliveries — one row per "
        "delivered answer, bounded by the questions the tenant's chunks ask.",
    ),
    IndexWalkAllowance(
        IReadChunkQuestionsRepository,
        "list_open_questions",
        ("answer_deliveries", "question_answers", "questions"),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkQuestionsRepository, "load_questions", ("answer_deliveries", "questions"), _TENANT_SNAPSHOT_REASON
    ),
    IndexWalkAllowance(IReadChunkRecordRepository, "list_all", ("chunks",), _TENANT_SNAPSHOT_REASON),
    IndexWalkAllowance(
        IReadChunkRecordRepository,
        "list_not_ready",
        (
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkRecordRepository,
        "newest_done",
        ("chunk_completed",),
        "the board's done floor reads completions newest first through `ix_chunk_completed_tenant_completed_at_id` "
        "and stops at its `LIMIT`: an ordered walk of the tenant prefix, bounded by the rows it returns.",
    ),
    IndexWalkAllowance(IReadChunkRecordRepository, "list_page", ("chunks",), _PAGED_LISTING_REASON),
    IndexWalkAllowance(
        IReadChunkRecordRepository,
        "pinned_to_actionless_hub_nodes",
        ("chunks",),
        "the hub's boot pass, once per tenant as the process starts: every live chunk of the tenant whose graph holds "
        "a hub node naming no action, in one statement — no index leads with the graph a chunk pins, and the read "
        "runs once per boot, never per request.",
    ),
    IndexWalkAllowance(
        IReadChunkRecordRepository,
        "list_ready",
        (
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkRecordRepository,
        "queue_keys",
        (
            "chunk_migrations",
            "chunk_restarts",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "transitions",
        ),
        _TENANT_SNAPSHOT_REASON,
    ),
    IndexWalkAllowance(
        IReadChunkRouteRepository, "load_all_routes", ("route_created", "route_released"), _TENANT_SNAPSHOT_REASON
    ),
    IndexWalkAllowance(IReadChunkWorkRefsRepository, "holder_candidates", ("chunks",), _TENANT_SNAPSHOT_REASON),
    IndexWalkAllowance(
        IReadChunkWorkRefsRepository,
        "live_work_refs_signature",
        (
            "chunk_completed",
            "chunk_demoted",
            "chunk_migrations",
            "chunk_pause_facts",
            "chunk_promoted",
            "chunk_restarts",
            "chunk_stopped",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "lease_facts",
            "question_answers",
            "questions",
            "requeues",
            "route_created",
            "route_released",
            "transitions",
        ),
        _SIGNATURE_REASON,
    ),
    IndexWalkAllowance(IReadConfigChanges, "page", ("config_changes",), _PAGED_LISTING_REASON),
    IndexWalkAllowance(
        IReadConfigChanges,
        "count",
        ("config_changes",),
        "a scalar count over the tenant's change rows, which grow only by configuration writes — one covering-index "
        "walk with no row loaded.",
    ),
    IndexWalkAllowance(
        IReadConfigImports,
        "commit_coordinates",
        ("artifacts",),
        _ONE_SHOT_IMPORT_REASON,
    ),
    IndexWalkAllowance(
        IReadCloseIntentCorpus,
        "pending_close_intents",
        ("close_intents",),
        "a one-tenant drain pass reads every close intent its tenant holds to keep the unretired ones: due-ness is the "
        "domain's backoff filter over the tenant's whole pending set, and no tenant-led key narrows to unretired.",
    ),
    IndexWalkAllowance(IReadDerivationCorpus, "candidacy", ("transcript_segments",), _DERIVATION_SWEEP_REASON),
    IndexWalkAllowance(
        IReadDerivationCorpus, "derivation_signature", ("chunks", "transcript_segments"), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(
        IReadDerivationCorpus, "derived_segment_ids", ("transcript_event_derivations",), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(IReadFindingRepository, "list_page", ("findings",), _PAGED_LISTING_REASON),
    IndexWalkAllowance(
        IReadFindingRepository,
        "distinct_classes",
        ("findings",),
        "the tenant-wide class options read every class in the tenant, including unloaded pages; it searches the "
        "tenant prefix of ix_findings_tenant_project_routine_class as a covering index, so no finding row is "
        "reconstituted. A project-filtered read searches its full equality prefix and needs no allowance.",
    ),
    IndexWalkAllowance(IReadGardenProposalRepository, "counts_by_class", ("garden_proposals",), _ANALYTICS_REASON),
    IndexWalkAllowance(
        IReadGardenProposalRepository,
        "list_all",
        ("garden_proposals",),
        _PAGED_LISTING_REASON,
    ),
    IndexWalkAllowance(
        IReadGardenProposalRepository,
        "list_page",
        ("garden_proposals",),
        _PAGED_LISTING_REASON,
    ),
    IndexWalkAllowance(IReadGardenTrendRepository, "facts_for_trend", ("finding_facts",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadOperationalAnalytics, "durations_by_graph", ("transitions",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadOperationalAnalytics, "durations_by_node", ("transitions",), _ANALYTICS_REASON),
    IndexWalkAllowance(
        IReadOperationalAnalytics, "outcomes_by_node", ("chunks", "lease_facts", "transitions"), _ANALYTICS_REASON
    ),
    IndexWalkAllowance(IReadOperationalAnalytics, "spend_by_chunk", ("usage_facts",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadOperationalAnalytics, "spend_by_graph", ("usage_facts",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadOperationalAnalytics, "spend_by_model", ("usage_facts",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadOperationalAnalytics, "spend_by_node", ("usage_facts",), _ANALYTICS_REASON),
    IndexWalkAllowance(IReadTraceStatus, "newest_export_cursor", ("trace_cursor",), _NEWEST_ROW_REASON),
    IndexWalkAllowance(IReadTraceSteps, "newest_cursor", ("trace_cursor",), _NEWEST_ROW_REASON),
    IndexWalkAllowance(
        IReadTranscriptEvents,
        "candidacy",
        ("chunks", "transcript_segments"),
        _DERIVATION_SWEEP_REASON,
    ),
    IndexWalkAllowance(
        IReadTranscriptEvents, "derivation_markers", ("transcript_event_derivations",), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(
        IReadTranscriptEvents, "derivation_signature", ("chunks", "transcript_segments"), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(
        IReadTranscriptEvents, "derived_segment_ids", ("transcript_event_derivations",), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(
        IReadTranscriptEvents, "visible_segment_ids", ("chunks", "transcript_segments"), _DERIVATION_SWEEP_REASON
    ),
    IndexWalkAllowance(
        IReadFlowLinesCorpus,
        "flow_lines_signature",
        (
            "chunk_completed",
            "chunk_demoted",
            "chunk_migrations",
            "chunk_pause_facts",
            "chunk_promoted",
            "chunk_restarts",
            "chunk_stopped",
            "chunks",
            "decision_resolutions",
            "decisions",
            "escalations",
            "lease_facts",
            "question_answers",
            "questions",
            "requeues",
            "route_created",
            "route_released",
            "transitions",
        ),
        _SIGNATURE_REASON,
    ),
    IndexWalkAllowance(IReadFlowViews, "flow_overviews", ("flows",), _TENANT_FLOWS_REASON),
    IndexWalkAllowance(
        IReadFlowViews,
        "active_flow_overviews",
        ("flows",),
        "The ordered tenant flow index is walked to test open submissions and recent facts before reconstitution.",
    ),
    IndexWalkAllowance(
        IReadWorkRefsCorpus,
        "live_work_refs_signature",
        (
            "chunk_completed",
            "chunk_demoted",
            "chunk_migrations",
            "chunk_pause_facts",
            "chunk_promoted",
            "chunk_restarts",
            "chunk_stopped",
            "chunks",
            "config_changes",
            "decision_resolutions",
            "decisions",
            "escalations",
            "lease_facts",
            "question_answers",
            "questions",
            "requeues",
            "route_created",
            "route_released",
            "transitions",
        ),
        _SIGNATURE_REASON,
    ),
    IndexWalkAllowance(
        IReadCadenceCorpus, "tenants_with_live_cadences", ("cadence_lifecycle_facts",), _CADENCE_CORPUS_REASON
    ),
]
