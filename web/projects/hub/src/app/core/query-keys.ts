import { chunkDetailKey, chunkWorkItemsKey } from 'fleet/shell';

/**
 * The TanStack Query keys the fleet reads under, in one place so the live-update
 * service ({@link ./live/hub-live-updates}) and the queries agree on what an SSE event
 * invalidates. Every key is namespaced under `hub`.
 */
export const hubHealthKey = ['hub', 'health'] as const;
/** The hub's flags read — `GET /api/flags`, read once at start and never refetched. */
export const hubFlagsKey = ['hub', 'flags'] as const;
export const hubChunksKey = ['hub', 'chunks'] as const;
/** The board's windowed chunk list and the all-time counts — both nested under
 * {@link hubChunksKey}, so every prefix invalidation of the chunk list refreshes them. */
export const hubBoardChunksKey = [...hubChunksKey, 'board'] as const;
export const hubChunkCountsKey = [...hubChunksKey, 'counts'] as const;
export const hubQueueKey = ['hub', 'queue'] as const;
/** The backlog's (`not_ready` list's) hub-ordered read (`GET /api/backlog`) — ranked
 * independently of the ready queue (`bzh:ranking-is-per-list`), so it gets its own
 * key rather than sharing {@link hubQueueKey}. */
export const hubBacklogKey = ['hub', 'backlog'] as const;
export const hubRunnersKey = ['hub', 'runners'] as const;
/** The tenant's subscriptions consolidated by account fingerprint (`GET /api/subscriptions`) — under
 * {@link hubRunnersKey}, so every registry invalidation re-reads it too. */
export const hubSubscriptionsKey = [...hubRunnersKey, 'subscriptions'] as const;
/** The host registry read (`GET /api/hosts`) — the hosts the runners view groups its runners under. */
export const hubHostsKey = ['hub', 'hosts'] as const;
/** The tenant's flows read (`GET /api/flows`) and every flow's record read nested under it. Tenant-wide, never
 * lensed: a branch's line is shared by every project landing on it. */
export const hubFlowsKey = ['hub', 'flows'] as const;
export const hubQuestionsKey = ['hub', 'questions'] as const;
/** The fleet-wide open-decision read (`GET /api/decisions`) — every gate awaiting a person. */
export const hubDecisionsKey = ['hub', 'decisions'] as const;
/** The hub settings read (`GET /api/admin/settings`). */
export const hubSettingsKey = ['hub', 'admin-settings'] as const;
/** The hub settings change history, paged. */
export const hubSettingsHistoryKey = ['hub', 'admin-settings-history'] as const;
/** The operational event feed's key prefix (`GET /api/events`) — a query
 * appends its filter set, so a filter change is its own cache entry and this prefix
 * closes every one of them on an SSE invalidation (TanStack's default prefix match). */
export const hubEventsKey = ['hub', 'events'] as const;
/** The Activity feed panel's backfill read (`GET /api/activity`) — a
 * one-shot read on mount, not re-invalidated by an SSE event: the live tee keeps the
 * feed current after mount, so nothing needs to re-GET this. */
export const hubActivityKey = ['hub', 'activity'] as const;
/** The fleet spend-since read's key prefix — the actual query key appends
 * the `since` instant, so an SSE invalidation naming just this prefix closes every
 * cached window at once (TanStack's default prefix match on `invalidateQueries`). */
export const hubFleetSpendKey = ['hub', 'fleet-spend'] as const;
/** The env timeline's key root (`GET /api/env-timeline`) — the board's Tracks layout. */
export const hubEnvTimelineKey = ['hub', 'env-timeline'] as const;
/** The env timeline's live reads — the window following now and each environment's present step. Each catches up
 * from its last answer with a small delta read, so an SSE invalidation of this prefix is cheap. */
export const hubEnvTimelineLiveKey = [...hubEnvTimelineKey, 'live'] as const;
export const hubGraphsKey = ['hub', 'graphs'] as const;
/** The marked graphs and nodes — `GET /api/marks/graphs`. */
export const hubGraphMarksKey = ['hub', 'graph-marks'] as const;
/** One mark image, immutable by its digest — `GET /api/marks/icons/{digest}`. */
export function hubMarkIconKey(tenant: string | null, digest: string): readonly unknown[] {
  return ['hub', 'mark-icon', tenant, digest];
}
/** The resolved-identity read — `GET /api/me`. No SSE event names an
 * identity change. */
export const hubMeKey = ['hub', 'me'] as const;
/** The configured login-provider list — `GET /api/auth/providers`. */
export const hubAuthProvidersKey = ['hub', 'auth', 'providers'] as const;
/** The members page's listing of the tenant's members — `GET /api/members`. Invalidated by
 * the membership mutations directly (no SSE event names a membership change). */
export const hubMembersKey = ['hub', 'members'] as const;
/** The root every live-configuration read shares — work sources, repositories,
 * secrets, and the change log. No SSE event names a change to these, so a write made
 * through another door shows only on a config read's next refetch. */
export const hubConfigKey = ['hub', 'config'] as const;
export const hubChecksKey = [...hubConfigKey, 'checks'] as const;
/** One config list — `GET /api/work-sources`, `/api/repositories`, or `/api/secrets` —
 * with whether retired records ride along in the key, so the two reads are separate
 * cache entries. */
export function hubConfigListKey(noun: string, includeRetired: boolean): readonly unknown[] {
  return [...hubConfigKey, noun, 'list', includeRetired];
}
/** One config record's show read, by noun and name. */
export function hubConfigRecordKey(noun: string, name: string | null): readonly unknown[] {
  return [...hubConfigKey, noun, 'record', name];
}
/** One record's change history — `GET /api/config/changes` filtered to one
 * `record_kind` + `record_key`. */
export function hubConfigHistoryKey(recordKind: string, recordKey: string | null): readonly unknown[] {
  return [...hubConfigKey, 'history', recordKind, recordKey];
}
/** The unfiltered change log — `GET /api/config/changes`, paged newest first. */
export const hubConfigChangesKey = [...hubConfigKey, 'changes'] as const;
/** The tenant settings read (`GET /api/settings`) — under {@link hubConfigKey}, so every urgency write refreshes the
 * default it names. Not {@link hubSettingsKey}, which caches another route's response. */
export const hubTenantSettingsKey = [...hubConfigKey, 'settings'] as const;
/** Every project of the tenant — `GET /api/projects`. Under {@link hubConfigKey}: a project is a configured record,
 * so every config write refreshes the list, and a project write invalidates the change log with it. */
export const hubUrgenciesKey = [...hubConfigKey, 'urgencies'] as const;
export function hubUrgencyIconKey(tenant: string | null, key: string | null, digest: string | null): readonly unknown[] {
  return ['hub', 'urgency-icon', tenant, key, digest];
}
export const hubProjectsKey = [...hubConfigKey, 'projects'] as const;
/** One project's record by id — `GET /api/projects/{project}`; under {@link hubProjectsKey}, so a projects write
 * refreshes it. `projectId` is nullable, `hubChunkKey`'s own null-tolerant shape, for the disabled-query rest state. */
export function hubProjectKey(projectId: string | null): readonly unknown[] {
  return [...hubProjectsKey, projectId];
}
/** One project's source or repository links — `GET /api/projects/{project}/source-links` or `…/repository-links`. */
export function hubProjectLinksKey(projectId: string | null, kind: 'source' | 'repository'): readonly unknown[] {
  return [...hubProjectsKey, projectId, 'links', kind];
}

/** The trailing element a read the project lens narrows adds to its key: the lens's project, `null` for the whole
 * tenant. */
export interface ProjectKeyPart {
  readonly project: string | null;
}

/** `key` narrowed to `project` — the key with a trailing {@link ProjectKeyPart}. Every lensed variant stays under
 * `key`, so a prefix invalidation of `key` (an SSE event, a mutation) reaches the reads of every lens at once, and two
 * lenses never share a cache entry. */
export function lensedKey(key: readonly unknown[], project: string | null): readonly unknown[] {
  const part: ProjectKeyPart = { project };
  return [...key, part];
}

/** The gardening tab's docket read — `GET /api/garden-proposals`. A `garden-changed` proposal frame stales it, and so
 * does a `chunk-changed` one, since a garden run files its proposals as its chunk moves on. */
export const hubGardenProposalsKey = ['hub', 'garden-proposals'] as const;
/** The gardening tab's routine list — `GET /api/routines`; a `garden-changed` frame for any gardening record stales
 * it. */
export const hubRoutinesKey = ['hub', 'routines'] as const;

/** The cadence list's key — `GET /api/projects/{project}/cadences`, or `GET /api/cadences` on All. A `garden-changed`
 * frame for a cadence, scope or routine stales it, and a `chunk-changed` one does too, since a cadence's errand
 * counts and next moments move as its runs start and end. */
export const hubCadencesKey = ['hub', 'cadences'] as const;

/** Every cadence's errands' key prefix — the live updates stale every cadence's errands at once. */
export const hubCadenceErrandsPrefixKey = ['hub', 'cadence-errands'] as const;

/** One cadence's errands — `GET /api/cadences/{cadence_id}/errands`. */
export function hubCadenceErrandsKey(cadenceId: string | null): readonly unknown[] {
  return [...hubCadenceErrandsPrefixKey, cadenceId];
}

/** One garden proposal's full record, keyed by id — `GET
 * /api/garden-proposals/{proposal_id}`, `hubGraphKey`'s own null-tolerant shape for
 * the disabled-query rest state. */
export function hubGardenProposalKey(proposalId: string | null): readonly unknown[] {
  return ['hub', 'garden-proposal', proposalId];
}

/** Every {@link hubFindingsKey} fan-out's prefix — a run filing findings stales every one at once. */
export const hubFindingsPrefixKey = ['hub', 'findings'] as const;

/** The docket detail's live evidence read — every finding named in `findingIds`,
 * fanned out and joined through `GET /api/findings/{finding_id}`. The
 * whole id list rides the key, so a different selected proposal is its own cache
 * entry. */
export function hubFindingsKey(findingIds: readonly string[]): readonly unknown[] {
  return [...hubFindingsPrefixKey, ...findingIds];
}

/** One finding read on its own through `GET /api/findings/{finding_id}` — the
 * detail pane's read, under its own prefix apart from {@link hubFindingsKey}'s
 * joined fan-out; pinned by `finding.query.spec.ts`'s "surfaces a failed
 * single-finding read as an error, even beside a fan-out over the same id". */
export const hubFindingPrefixKey = ['hub', 'finding'] as const;

/** @see hubFindingPrefixKey */
export function hubFindingKey(findingId: string | null): readonly unknown[] {
  return [...hubFindingPrefixKey, findingId];
}

/** The findings triage bucket read's key prefix — the triage surface's own `GET
 * /api/findings?routine=&scope=` read (as distinct from {@link hubFindingsKey}'s
 * by-id fan-out). A triage exit mutation invalidates this bare prefix, covering
 * both paged buckets and distinct class options across filters and lenses. */
export const hubFindingsBucketPrefixKey = ['hub', 'findings-bucket'] as const;

/** A filtered findings page series. Null routine/scope mean the entire dimension;
 * null state means the explicit All-states choice, distinct from the default live. */
export function hubFindingsBucketKey(routine: string | null, scope: string | null, className?: string | null, state?: string | null): readonly unknown[] {
  return [...hubFindingsBucketPrefixKey, 'pages', routine, scope, className ?? null, state ?? null];
}

export function hubFindingClassesKey(routine: string | null, scope: string | null): readonly unknown[] {
  return [...hubFindingsBucketPrefixKey, 'classes', routine, scope];
}

/** One work item read by its source pointer, keyed by the pair — `GET
 * /api/work-sources/{source}/items/{ref}`. `hubGraphKey`'s own null-tolerant shape. */
export function hubWorkItemKey(source: string | null, ref: string | null): readonly unknown[] {
  return ['hub', 'work-item', source, ref];
}

/** A linked-work-items fan-out read — every `[source, ref]` pointer in `pointers`,
 * keyed by the whole list so a different pointer set is its own cache entry. */
export function hubWorkItemsKey(pointers: readonly (readonly [string, string])[]): readonly unknown[] {
  return ['hub', 'work-items', ...pointers.flatMap(([source, ref]) => [source, ref])];
}
/** The scope list — `GET /api/scopes`; a `garden-changed` frame for any gardening record stales it,
 * `hubRoutinesKey`'s own standing. */
export const hubScopesKey = ['hub', 'scopes'] as const;

/** Every routine trend read's key prefix — a garden run's chunk frame stales every routine and window at once. */
export const hubRoutineTrendPrefixKey = ['hub', 'routine-trend'] as const;

/** One routine's inflow-against-outflow trend over its sliding window — `GET /api/routines/trend`. The window's
 * width and period ride the key; its start and end are read at each fetch, so neither does. `routineName` is nullable,
 * `hubChunkKey`'s own null-tolerant shape, for the disabled-query rest state. */
export function hubRoutineTrendKey(routineName: string | null, days: number, periodDays: number): readonly unknown[] {
  return [...hubRoutineTrendPrefixKey, routineName, days, periodDays];
}

/** Every routine sweeps read's key prefix — a garden run's chunk frame stales every routine and window at once. */
export const hubRoutineSweepsPrefixKey = ['hub', 'routine-sweeps'] as const;

/** One routine's last-swept table and measurement series — `GET /api/routines/{routine_id}/sweeps`, keyed by id
 * since the route itself is, and by its sliding window's width, `hubRoutineTrendKey`'s own reason. `routineId` is
 * nullable, `hubChunkKey`'s own null-tolerant shape, for the disabled-query rest state. */
export function hubRoutineSweepsKey(routineId: string | null, days: number): readonly unknown[] {
  return [...hubRoutineSweepsPrefixKey, routineId, days];
}

/** One routine's garden-proposal counts read's key prefix — `GET
 * /api/routines/proposal-counts`. The full key appends the routine and its sliding window's width, `hubRoutineTrendKey`'s
 * own reason, so
 * invalidating this bare prefix closes every cached routine/window combination at
 * once (TanStack's default prefix match). */
export const hubRoutineProposalCountsPrefixKey = ['hub', 'routine-proposal-counts'] as const;

/** @see hubRoutineProposalCountsPrefixKey — `routineName` is nullable,
 * `hubRoutineTrendKey`'s own null-tolerant shape, for the disabled-query rest state
 * while no routine is selected. */
export function hubRoutineProposalCountsKey(routineName: string | null, days: number): readonly unknown[] {
  return [...hubRoutineProposalCountsPrefixKey, routineName, days];
}

/** One routine's recorded scope baselines, keyed by routine id — `GET
 * /api/routines/{routine_id}/baselines`. */
export function hubRoutineBaselinesKey(routineId: string): readonly unknown[] {
  return ['hub', 'routines', routineId, 'baselines'];
}

/** One routine's linked scope set, keyed by routine id — `GET
 * /api/routines/{routine_id}/scopes`. `routineId` is nullable, `hubChunkKey`'s own
 * null-tolerant shape, for the disabled-query rest state. */
export function hubRoutineScopesKey(routineId: string | null): readonly unknown[] {
  return [...hubRoutineScopesPrefixKey, routineId, 'scopes'];
}

/** Every {@link hubRoutineScopesKey}'s prefix — a routine or scope write stales every routine's linked set at once. */
export const hubRoutineScopesPrefixKey = ['hub', 'routine'] as const;

/** One scope's linked routine set, keyed by slug — `GET /api/scopes/{slug}/routines`,
 * the reverse of {@link hubRoutineScopesKey}. `scopeSlug` is nullable, `hubChunkKey`'s
 * own null-tolerant shape, for the disabled-query rest state. */
export function hubScopeRoutinesKey(scopeSlug: string | null): readonly unknown[] {
  return [...hubScopeRoutinesPrefixKey, scopeSlug, 'routines'];
}

/** Every {@link hubScopeRoutinesKey}'s prefix — a routine or scope write stales every scope's linked set at once. */
export const hubScopeRoutinesPrefixKey = ['hub', 'scope'] as const;

/** Every garden run list's key prefix — a run is a chunk, so a `chunk-changed` frame stales every window at once. */
export const hubRunsPrefixKey = ['hub', 'runs'] as const;

/** The garden run list's key — `GET /api/runs`, windowed by `since` alone, so a new
 * `since` is its own cache entry. */
export function hubRunsKey(since: string): readonly unknown[] {
  return [...hubRunsPrefixKey, since];
}

/** One run's own delta, keyed by chunk id — `GET /api/runs/{chunk_id}`. Nullable,
 * `hubChunkKey`'s own null-tolerant shape, for the disabled-query rest state while no
 * run is selected. */
export function hubRunDeltaKey(chunkId: string | null): readonly unknown[] {
  return ['hub', 'run', chunkId];
}

/** One chunk's full aggregate, keyed by id — `fleet`'s plane-root {@link chunkDetailKey} at the hub's root, so the hub's
 * registry prefix and the shared chunk page's cache entry are one value. */
export function hubChunkKey(chunkId: string | null): readonly unknown[] {
  return chunkDetailKey('hub', chunkId);
}

/** One chunk's related work items (issue body + comments), keyed by id. */
export function hubChunkWorkItemsKey(chunkId: string | null): readonly unknown[] {
  return chunkWorkItemsKey('hub', chunkId);
}

/** The root of the board's own work-items cache — its batches and its per-chunk holds. Outside the `[hub, chunk, id]`
 * prefixes, so a chunk's own change does not re-run the batch holding it. */
const hubBoardWorkItemsKey: readonly unknown[] = ['hub', 'board-work-items'];

/** The root of the board's per-chunk holds. */
const hubBoardChunkWorkItemsRootKey: readonly unknown[] = [...hubBoardWorkItemsKey, 'chunk'];

/** One batch of the board's work-items read, keyed by its sorted chunk ids. */
export function hubWorkItemsBatchKey(chunkIds: readonly string[]): readonly unknown[] {
  return [...hubBoardWorkItemsKey, 'batch', chunkIds];
}

/** One chunk's work items as the board's bulk read answered them, without comments, held apart from
 * {@link hubChunkWorkItemsKey}: the dock reads that entry for its comments, which a bulk answer does not carry, so the
 * board never writes it. */
export function hubBoardChunkWorkItemsKey(chunkId: string): readonly unknown[] {
  return [...hubBoardChunkWorkItemsRootKey, chunkId];
}

/** One minted graph's full structure, keyed by id. */
export function hubGraphKey(graphId: string | null): readonly unknown[] {
  return ['hub', 'graph', graphId];
}
