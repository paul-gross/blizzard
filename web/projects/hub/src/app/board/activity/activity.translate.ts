import type { ActivityView } from 'fleet/hub-api';
import {
  HubEventKind, openLookup, translateChunkCause, translateRunnerKind,
  type ActivityFact, type HubEventData, type HubEventType,
} from 'fleet/shell';

const activityTypes = openLookup<ActivityView['type'], HubEventType>({
  'chunk-changed': HubEventKind.CHUNK_CHANGED,
  'runner-changed': HubEventKind.RUNNER_CHANGED,
  'event-logged': HubEventKind.EVENT_LOGGED,
}, (raw) => ({ kind: 'unknown', raw }));

/** A row's `cause` and `kind` in the live frame's shape. */
function translateVocabularies(
  type: HubEventType, cause: string | null | undefined, kind: string | null | undefined,
): Pick<HubEventData, 'cause' | 'runner_kind' | 'kind'> {
  const translated = cause === undefined ? {} : { cause: cause === null ? null : translateChunkCause(cause) };
  if (kind === undefined) return translated;
  if (type !== HubEventKind.RUNNER_CHANGED) return { ...translated, kind };
  return { ...translated, runner_kind: kind === null ? null : translateRunnerKind(kind) };
}

/** Translate a durable activity row into the same facts the live feed uses. */
export function translateActivityRow(row: ActivityView): ActivityFact {
  const { at, type, key, cause, kind, ...data } = row;
  const eventType = activityTypes(type);
  const raw = typeof eventType === 'string' ? {} : { raw: row };
  return { at: Date.parse(at), type: eventType, key, data: { ...data, ...translateVocabularies(eventType, cause, kind), key, ...raw } };
}
