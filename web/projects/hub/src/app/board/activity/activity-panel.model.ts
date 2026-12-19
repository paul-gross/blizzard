import { asyncState, type AsyncStateQuery, compactRef, formatClockTime, openWord, runnerDisplayName } from 'fleet/core';
import { type KitAsyncStateValue } from 'fleet/kit';
import { HubChunkCauseKind, HubEventKind, type ActivityFact, type HubRunnerChangeKind } from 'fleet/shell';
import { HubRunnerKind } from 'fleet/sse';
import { type ActivityRow } from './activity-view';
import { summarizeChunkChange } from './chunk-change-summary';
import { type LoggedEvent } from '../../core/live/hub-live-updates';

/** The verb each known runner change kind reads as. */
const RUNNER_CHANGE_VERB: Readonly<Record<HubRunnerKind, string>> = {
  [HubRunnerKind.PAUSED]: 'paused',
  [HubRunnerKind.RESUMED]: 'resumed',
  [HubRunnerKind.LOCALLY_PAUSED]: 'locally paused',
  [HubRunnerKind.LOCALLY_RESUMED]: 'locally resumed',
  [HubRunnerKind.ADDED]: 'added to the fleet',
  [HubRunnerKind.REGISTERED]: 'registered',
  [HubRunnerKind.HEARTBEAT]: 'heartbeat',
  [HubRunnerKind.EXTERNAL_USAGE]: 'external-usage',
  [HubRunnerKind.RETIRED]: 'retired',
  [HubRunnerKind.REINSTATED]: 'reinstated',
  [HubRunnerKind.TOKEN_REVOKED]: 'had its token revoked',
};

/** A runner change's verb: an unknown kind reads raw, an absent one as `changed`. */
function runnerChangeVerb(kind: HubRunnerChangeKind | null | undefined): string {
  if (typeof kind === 'string') return RUNNER_CHANGE_VERB[kind];
  return kind?.raw || 'changed';
}

/**
 * A `runner-changed` frame as prose, naming the runner by display name — e.g.
 * `runner atlas/r-claude paused by operator`, or `runner atlas/r-claude locally paused by runner-ceiling — spend ceiling
 * reached`. An unknown kind renders raw — pinned by
 * `activity-panel.spec.ts`'s "renders a runner-changed frame of an unrecognized kind as
 * its raw kind, keeping the row".
 */
function summarizeRunnerChange(data: LoggedEvent['data'], hostNames: ReadonlyMap<string, string>): string {
  const runner = `runner ${data.runner_id ? runnerDisplayName(data.runner_id, data.runner_name, hostNames.get(data.runner_id)) : '—'}`;
  const verb = runnerChangeVerb(data.runner_kind);
  const by = data.by ? ` by ${data.by}` : '';
  const reason = data.reason ? ` — ${data.reason}` : '';
  return `${runner} ${verb}${by}${reason}`;
}

/** A rendered row's message (line 1) and optional detail (line 2, `chunk-changed`
 * only — see {@link summarizeChunkChange}). */
interface RowSummary {
  readonly message: string;
  readonly detail?: string;
}

/**
 * A human-readable summary of a hub event, two lines for `chunk-changed`. Maps the
 * known event vocabulary onto plain phrasing; an unknown type degrades to
 * its raw name rather than dropping the row.
 */
function summarize(event: LoggedEvent, hostNames: ReadonlyMap<string, string>): RowSummary {
  const chunk = event.data.chunk_id ? compactRef(event.data.chunk_id) : '';
  switch (event.type) {
    case HubEventKind.CHUNK_CHANGED: {
      const { transition, runner } = summarizeChunkChange(event.data, hostNames);
      return { message: transition, detail: runner };
    }
    case HubEventKind.QUESTION_ASKED:
      return { message: `${chunk} asked a question` };
    case HubEventKind.QUESTION_ANSWERED:
      return { message: `${chunk} question answered` };
    case HubEventKind.DECISION_OPENED:
      return { message: `${chunk} gate opened` };
    case HubEventKind.DECISION_RESOLVED:
      return { message: `${chunk} gate resolved` };
    case HubEventKind.QUEUE_CHANGED:
      return { message: 'ready queue changed' };
    case HubEventKind.RUNNER_CHANGED:
      return { message: summarizeRunnerChange(event.data, hostNames) };
    case HubEventKind.EVENT_LOGGED:
      return {
        message: `${chunk || (event.data.runner_id ? runnerDisplayName(event.data.runner_id, event.data.runner_name, hostNames.get(event.data.runner_id)) : '—')} · ${event.data.severity ?? '—'} ${event.data.kind ?? '—'}`,
      };
    default:
      return { message: openWord(event.type) };
  }
}

/** Lifts the chunk's short id off the front of a message that opens with it, so the row can draw it as a ref. */
function splitLeadingRef(event: LoggedEvent, summary: RowSummary): RowSummary & Pick<ActivityRow, 'chunkRef'> {
  const chunkRef = event.data.chunk_id ? compactRef(event.data.chunk_id) : '';
  if (chunkRef === '' || !summary.message.startsWith(chunkRef)) return summary;
  return { ...summary, chunkRef, message: summary.message.slice(chunkRef.length) };
}

/** Shape one activity row into a {@link LoggedEvent}, so {@link summarize} runs unchanged
 * over backfilled and live frames. `seq` is caller-assigned and serves only as a stable
 * `track` key, never for ordering (that's `at`). */
function fromActivity(row: ActivityFact, seq: number): LoggedEvent {
  return { ...row, seq };
}

/** The backfill read shaped into {@link LoggedEvent}s, each given a distinct negative `seq`
 * (see {@link fromActivity}). Empty until the first read resolves. */
export function backfillEvents(rows: readonly ActivityFact[] | undefined): readonly LoggedEvent[] {
  return (rows ?? []).map((row, i) => fromActivity(row, -1 - i));
}

/** Whether a frame reports its chunk deleted. */
function isChunkDeletion(event: LoggedEvent): boolean {
  return event.type === HubEventKind.CHUNK_CHANGED && event.data.cause === HubChunkCauseKind.DELETED;
}

/** The backfill and live feeds merged and deduped by `key` — a backfilled row whose `key`
 * also names a live frame is dropped, a keyless row always stays — with a deleted chunk's
 * facts suppressed per `blizzard-context:/domain/operations.md` §The activity feed, sorted
 * oldest → newest on `at` and capped to the newest `limit`. */
export function mergeActivityFeeds(
  backfill: readonly LoggedEvent[],
  live: readonly LoggedEvent[],
  limit: number,
): readonly LoggedEvent[] {
  const liveKeys = new Set(live.flatMap((event) => (event.key ? [event.key] : [])));
  const backfillOnly = backfill.filter((event) => !event.key || !liveKeys.has(event.key));
  // A replayed live frame is stamped with its receipt time; the backfill row for the same
  // fact carries the event's real time, so that time wins on a key collision.
  const backfillTimes = new Map(backfill.flatMap((event) => (event.key ? [[event.key, event.at] as const] : [])));
  const liveTimed = live.map((event) => {
    const at = event.key ? backfillTimes.get(event.key) : undefined;
    return at === undefined ? event : { ...event, at };
  });
  const deleted = new Set([...backfill, ...live].flatMap((event) => (isChunkDeletion(event) && event.data.chunk_id ? [event.data.chunk_id] : [])));
  const combined = [...backfillOnly, ...liveTimed]
    .filter((event) => !event.data.chunk_id || !deleted.has(event.data.chunk_id) || isChunkDeletion(event))
    .sort((a, b) => a.at - b.at);
  return combined.length > limit ? combined.slice(combined.length - limit) : combined;
}

/** The merged feed newest-first, each frame shaped into its display row, runners named with their host from `hostNames`. */
export function activityRows(merged: readonly LoggedEvent[], hostNames: ReadonlyMap<string, string>): readonly ActivityRow[] {
  return merged
    .map((event) => ({
      seq: event.seq,
      type: openWord(event.type),
      time: formatClockTime(event.at),
      ...splitLeadingRef(event, summarize(event, hostNames)),
    }))
    .reverse();
}

/** The panel's async state: a hard SSE auth failure reads as `'error'` whatever the
 * backfill holds; otherwise the backfill query's own triad ({@link asyncState}). */
export function activityPanelState(authFailed: boolean, query: AsyncStateQuery, isEmpty: boolean): KitAsyncStateValue {
  if (authFailed) return 'error';
  return asyncState(query, isEmpty);
}
