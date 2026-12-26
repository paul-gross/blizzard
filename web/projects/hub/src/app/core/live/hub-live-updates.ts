import { isActivityEvent } from './activity-event.translate';
import { DestroyRef, type EffectRef, EnvironmentInjector, Injectable, type Signal, effect, inject, signal, untracked } from '@angular/core';
import { QueryClient } from '@tanstack/angular-query-experimental';

import {
  FLEET_CLOCK,
  HUB_EVENT_TYPES,
  HubChunkCauseKind,
  HubEventKind,
  INVALIDATION_COALESCE_WINDOW_MS,
  LiveInvalidationSpine,
  SseService,
  type HubEventData,
  type HubEventType,
  type ActivityFact,
  translateHubEvent,
  type SseStatus,
  hubEventStreamUrl,
  openLookup,
} from 'fleet/shell';

import {
  hubActivityKey,
  hubBacklogKey,
  hubCadenceErrandsPrefixKey,
  hubCadencesKey,
  hubChunkKey,
  hubChunksKey,
  hubEnvTimelineLiveKey,
  hubEventsKey,
  hubFleetSpendKey,
  hubFindingPrefixKey,
  hubFindingsBucketPrefixKey,
  hubFindingsPrefixKey,
  hubFlowsKey,
  hubGardenProposalKey,
  hubGardenProposalsKey,
  hubQuestionsKey,
  hubDecisionsKey,
  hubQueueKey,
  hubUrgenciesKey,
  hubHostsKey,
  hubRoutineProposalCountsPrefixKey,
  hubRoutineScopesPrefixKey,
  hubRoutineSweepsPrefixKey,
  hubRoutineTrendPrefixKey,
  hubRoutinesKey,
  hubRunDeltaKey,
  hubRunnersKey,
  hubRunsPrefixKey,
  hubScopeRoutinesPrefixKey,
  hubScopesKey,
} from '../query-keys';
import { HUB_PROJECT_FILTER } from '../project-filter';
import { invalidatesOnReopen } from '../cache-lifetime';

/**
 * The one shape the Activity feed reads a frame through, live or backfilled: the
 * shared domain payload, used by both the live and backfilled feed.
 */
export type LoggedEventData = HubEventData;

/** The named chunk's own detail key, when the frame names a chunk. */
function chunkDetailKeys(data: HubEventData): readonly (readonly unknown[])[] {
  return 'chunk_id' in data && data.chunk_id ? [hubChunkKey(data.chunk_id)] : [];
}

/** A chunk-changed frame invalidates the fleet list, the ready queue (a status flip
 * can add or remove a chunk from it), that chunk's own detail when the payload names
 * one, and the fleet spend-since read: usage rides the same fact a chunk-changed
 * reports, so a chunk's derived cost total and the fleet-wide spend both
 * derive from it — the prefix key closes every cached window. It also stales the
 * Events tab's feed: an escalation surfaces as a `chunk-changed` frame (status flips
 * to `needs_human`), and the feed unifies open escalations with logged events, so a
 * status flip that carries an escalation must re-read it too. A deletion also stales
 * the Activity backfill, which drops the deleted chunk's facts. */
function chunkChangedKeys(data: HubEventData): readonly (readonly unknown[])[] {
  return [
    hubChunksKey,
    hubQueueKey,
    hubUrgenciesKey,
    ...chunkDetailKeys(data),
    hubFleetSpendKey,
    hubEventsKey,
    // A routed chunk's move, escalation or usage moves its block on the Tracks layout.
    hubEnvTimelineLiveKey,
    ...(chunkEnded(data) ? [hubQuestionsKey, hubDecisionsKey] : []),
    ...(chunkDeleted(data) ? [hubActivityKey] : []),
    ...gardenRunKeys(data),
  ];
}

/** What a garden run's move stales: a run is a chunk, so its start and end ride `chunk-changed`. They move the run
 * lists and the run's own delta, every cadence's errand states, last runs and counts, and — since a run files its
 * findings, proposals, sweeps and baselines, and a review run mints the scopes it names, as its chunk moves on —
 * every findings read, the scope list, the proposal docket, and every routine's proposal counts, trend, sweeps and
 * the routine list its baselines sit under. The frame does not say
 * whether its chunk is a garden run, so every chunk frame stales them; only a mounted gardening read re-fetches. */
function gardenRunKeys(data: HubEventData): readonly (readonly unknown[])[] {
  return [
    hubRunsPrefixKey,
    ...('chunk_id' in data && data.chunk_id ? [hubRunDeltaKey(data.chunk_id)] : []),
    hubCadencesKey,
    hubCadenceErrandsPrefixKey,
    hubGardenProposalsKey,
    hubRoutineProposalCountsPrefixKey,
    hubFindingsBucketPrefixKey,
    hubFindingPrefixKey,
    hubFindingsPrefixKey,
    hubScopesKey,
    hubRoutineTrendPrefixKey,
    hubRoutineSweepsPrefixKey,
    hubRoutinesKey,
  ];
}

/** What a gardening write stales, by the record its `kind` names. A proposal's stales the docket, that proposal's
 * record and every routine's proposal counts. A cadence, scope or routine's stales all three lists and every cadence's
 * errands, and every routine's and scope's linked set: a cadence's attention and errands read its routines and scopes,
 * a routine shows the cadences keeping it, and a link moves both sides' sets. */
function gardenChangedKeys(data: HubEventData): readonly (readonly unknown[])[] {
  if (data.kind?.startsWith('proposal-')) {
    return [
      hubGardenProposalsKey,
      ...(data.subject_id ? [hubGardenProposalKey(data.subject_id)] : []),
      hubRoutineProposalCountsPrefixKey,
    ];
  }
  return [
    hubCadencesKey,
    hubCadenceErrandsPrefixKey,
    hubScopesKey,
    hubRoutinesKey,
    hubRoutineScopesPrefixKey,
    hubScopeRoutinesPrefixKey,
  ];
}

/** Whether a chunk-changed frame reports the chunk ended — the hub's own `terminal` flag. */
function chunkEnded(data: HubEventData): boolean {
  return 'terminal' in data && data.terminal === true;
}

/** Whether a chunk-changed frame reports the chunk deleted. */
function chunkDeleted(data: HubEventData): boolean {
  return data.cause === HubChunkCauseKind.DELETED;
}

/** A question-asked/-answered frame invalidates the fleet-wide ask list (the right
 * rail surfaces an ask on a chunk nobody has selected, so it cannot ride on the
 * chunk's own detail read), the fleet list, and that chunk's detail when named —
 * both flip the derived status to/from `waiting_on_human`. */
function chunkQuestionKeys(data: HubEventData): readonly (readonly unknown[])[] {
  return [hubQuestionsKey, hubChunksKey, ...chunkDetailKeys(data)];
}

/** A decision-opened/-resolved frame invalidates the fleet list, the fleet-wide
 * open-decision list, and that chunk's detail when named — same status-flip
 * reasoning as {@link chunkQuestionKeys}. */
function chunkDecisionKeys(data: HubEventData): readonly (readonly unknown[])[] {
  return [hubChunksKey, hubDecisionsKey, ...chunkDetailKeys(data)];
}

/**
 * The event → query-key invalidation registry — the single place a live
 * event names what it stales, so wiring a new live feature into the SSE spine is
 * adding a row here, not a `case` in {@link LiveInvalidationSpine.dispatch}. Exhaustive
 * over {@link HubEventKind} (a compile-time guard, same intent as `STATUS_LANE`): a
 * new event type added to the generated vocabulary is then a compile error here until
 * it is given a row, instead of silently dispatching to nothing. A type a newer hub sends
 * before then stales nothing.
 *
 * The live-update service re-reads a query on the events its row names; the poll is a
 * backstop for a dropped frame, never the primary freshness path.
 */
const EVENT_INVALIDATION_REGISTRY = openLookup<HubEventKind, (data: HubEventData) => readonly (readonly unknown[])[]>(
  {
    [HubEventKind.CHUNK_CHANGED]: chunkChangedKeys,
    [HubEventKind.QUESTION_ASKED]: chunkQuestionKeys,
    [HubEventKind.QUESTION_ANSWERED]: chunkQuestionKeys,
    [HubEventKind.DECISION_OPENED]: chunkDecisionKeys,
    [HubEventKind.DECISION_RESOLVED]: chunkDecisionKeys,
    // A backlog reorder fires the same event as a ready-queue one (no distinct
    // payload key, `bzh:ranking-is-per-list`), so both cached orders invalidate.
    [HubEventKind.QUEUE_CHANGED]: () => [hubQueueKey, hubBacklogKey, hubUrgenciesKey],
    // A host's usage samples arrive only as its spenders' frames, so a runner frame re-reads the hosts too.
    [HubEventKind.RUNNER_CHANGED]: () => [hubRunnersKey, hubHostsKey, hubEnvTimelineLiveKey],
    // Membership and host order both affect the runner list, so a host frame re-reads both registries.
    [HubEventKind.HOST_CHANGED]: () => [hubHostsKey, hubRunnersKey],
    // A flow fact moves the line every flow read and every card's place shows, and the named chunk's record.
    [HubEventKind.FLOW_CHANGED]: (data) => [hubFlowsKey, hubChunksKey, ...chunkDetailKeys(data)],
    [HubEventKind.GARDEN_CHANGED]: gardenChangedKeys,
    [HubEventKind.EVENT_LOGGED]: (data) => [hubEventsKey, ...chunkDetailKeys(data)],
  },
  () => () => [],
);

/**
 * One event recorded for the Activity feed: its stream arrival order (`seq` — a stable, monotonic client
 * key), its board vocabulary `type`, the parsed `data`, and the client-side arrival time `at` (ms epoch;
 * the hub frames carry no timestamp of their own). Unknown event names retain their raw value.
 *
 * `key` is `data.key` (`KeyedEvent`), lifted to the top level. Absent on a frame
 * from a hub that predates this stamp.
 */
export interface LoggedEvent extends ActivityFact {
  readonly seq: number;
}

/**
 * Recent-event ring cap for *this live tee alone* — matches the broker's replay history
 * depth so the ring never holds more than a fresh connect's
 * own replay tail could ever deliver. It bounds only this ring, not what any
 * consumer renders.
 */
const LOG_LIMIT = 256;

/**
 * The live-update spine of the board: one SSE subscription to the hub's event stream
 * that **invalidates or patches TanStack queries** so every live view keeps streaming
 * while the cache stays truthful. It is the sanctioned bridge from the
 * {@link SseService} transport to the query cache — the one place SSE meets reads.
 *
 * The coalescing dispatch and reconnect-then-re-GET gap recovery are
 * {@link LiveInvalidationSpine}'s, configured here with
 * {@link EVENT_INVALIDATION_REGISTRY} — see that registry's doc for what each event
 * type stales. What stays here is what only the hub's own service does: tee the same
 * event feed into {@link log}, a bounded ring the Activity feed panel renders.
 * Because the spine's `onFrame` hook records every frame before dispatch runs, the
 * broker's connect-time replay (its buffered history) lands in the log as backfill for
 * free. The tee is where the feed's noise floor is set — {@link isActivityEvent} mutes
 * frames an operator cannot act on, and only there, never on the dispatch side.
 */
@Injectable({ providedIn: 'root' })
export class HubLiveUpdates {
  private readonly sse = inject(SseService);
  private readonly queryClient = inject(QueryClient);
  private readonly injector = inject(EnvironmentInjector);
  private readonly destroyRef = inject(DestroyRef);
  private readonly clock = inject(FLEET_CLOCK);
  private readonly projectFilter = inject(HUB_PROJECT_FILTER);
  /** The project the open stream is narrowed to — the filter's value when the stream last opened. */
  private streamProject: string | null = null;
  /** Watches the project filter once {@link start} has run; `null` before. */
  private lensRef: EffectRef | null = null;
  private seq = 0;
  private readonly _log = signal<readonly LoggedEvent[]>([]);
  private readonly spine = new LiveInvalidationSpine<HubEventData, HubEventType>({
    sse: this.sse,
    queryClient: this.queryClient,
    injector: this.injector,
    destroyRef: this.destroyRef,
    streamUrl: () => hubEventStreamUrl(this.streamProject),
    eventTypes: HUB_EVENT_TYPES,
    registry: (type) => typeof type === 'string' ? EVENT_INVALIDATION_REGISTRY(type) : () => [],
    mapFrame: translateHubEvent,
    coalesceWindowMs: INVALIDATION_COALESCE_WINDOW_MS,
    invalidatesOnReopen,
    onFrame: (type, data) => this.record(type, data),
  });

  /** Connection lifecycle for the header status, or `idle` before {@link start}. */
  get status(): Signal<SseStatus> {
    return this.spine.status;
  }

  /** `true` once the stream closed on a `401` — a session that expired
   * mid-stream; `false` before
   * {@link start} and for the whole life of a stream that never sees one. */
  get authFailed(): Signal<boolean> {
    return this.spine.authFailed;
  }

  /**
   * The recent-event feed for the Activity feed, oldest → newest, capped at
   * {@link LOG_LIMIT} and excluding the muted frames ({@link isActivityEvent}). Empty before
   * {@link start}.
   */
  get log(): Signal<readonly LoggedEvent[]> {
    return this._log.asReadonly();
  }

  /**
   * Open the live stream and wire it to the query cache. Idempotent — a second call
   * is a no-op. Auto-closes on the caller's {@link DestroyRef} (the app teardown).
   *
   * The stream follows the project filter ({@link HUB_PROJECT_FILTER}): it opens with the filter's `?project=`, and when
   * the filter changes it is closed and reopened on the new one — one stream at a time, the feed ring emptied for the
   * new stream's replay to refill. An app that provides no filter never reopens.
   */
  start(): void {
    if (this.lensRef !== null) return;
    this.streamProject = untracked(this.projectFilter);
    this.spine.start();
    // `untracked` around the `effect()` call: `start()` runs inside the app root's own effect (`app.ts`), and an effect
    // created there must not be tracked by it (NG0602) — the same guard the spine puts on its own effects.
    this.lensRef = untracked(() =>
      effect(
        () => {
          const project = this.projectFilter();
          if (project === this.streamProject) return;
          untracked(() => this.reopen(project));
        },
        { injector: this.injector },
      ),
    );
  }

  /** Close the stream and open it again narrowed to `project`, with the feed ring emptied. */
  private reopen(project: string | null): void {
    this.streamProject = project;
    this._log.set([]);
    this.spine.restart();
  }

  /** Append one frame to the bounded Activity feed ring, dropping the oldest past the cap.
   * Frames the feed mutes ({@link isActivityEvent}) never enter the ring — and never consume
   * a `seq`, so the panel's row keys stay dense. */
  private record(type: HubEventType, data: LoggedEventData): void {
    if (!isActivityEvent(type, data)) return;
    this._log.update((prev) => {
      // A question/decision notification and its chunk frame report the same
      // fact. Prefer the latter's fuller state regardless of arrival order;
      // replayed keyed frames also occupy just one slot in this bounded ring.
      const existing = data.key ? prev.findIndex((event) => event.key === data.key) : -1;
      if (existing >= 0) {
        if (prev[existing].type === HubEventKind.CHUNK_CHANGED && type !== HubEventKind.CHUNK_CHANGED) return prev;
        const replacement: LoggedEvent = { seq: prev[existing].seq, at: prev[existing].at, type, data, key: data.key ?? undefined };
        return [...prev.slice(0, existing), replacement, ...prev.slice(existing + 1)];
      }
      const entry: LoggedEvent = { seq: ++this.seq, type, data, at: this.clock(), key: data.key ?? undefined };
      const next = [...prev, entry];
      return next.length > LOG_LIMIT ? next.slice(next.length - LOG_LIMIT) : next;
    });
  }
}
