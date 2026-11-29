import {
  ActivityChunkChangeCause, ActivityRunnerChangeKind, HubEventKind, translateChunkCause, translateRunnerKind,
  type HubChunkCause, type HubEventData, type HubEventType, type HubRunnerChangeKind,
} from 'fleet/shell';

/** The durable Activity vocabulary; this policy does not control invalidation. */
const ACTIVITY_RUNNER_KINDS: ReadonlySet<HubRunnerChangeKind> = new Set(Object.values(ActivityRunnerChangeKind).map(translateRunnerKind));
const ACTIVITY_CHUNK_CAUSES: ReadonlySet<HubChunkCause> = new Set(Object.values(ActivityChunkChangeCause).map(translateChunkCause));

/** Only facts with durable Activity rows enter the live feed. */
export function isActivityEvent(type: HubEventType, data: HubEventData): boolean {
  if (type === HubEventKind.CHUNK_CHANGED) return data.cause != null && ACTIVITY_CHUNK_CAUSES.has(data.cause);
  if (type === HubEventKind.RUNNER_CHANGED) return data.runner_kind != null && ACTIVITY_RUNNER_KINDS.has(data.runner_kind);
  return type === HubEventKind.EVENT_LOGGED;
}
