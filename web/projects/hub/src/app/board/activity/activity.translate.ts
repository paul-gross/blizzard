import type { ActivityView } from 'fleet/hub-api';
import { HubEventKind, openLookup, type ActivityFact, type HubEventType } from 'fleet/shell';
import { translateCauseAndKind } from 'fleet/sse';

const activityTypes = openLookup<ActivityView['type'], HubEventType>({
  'chunk-changed': HubEventKind.CHUNK_CHANGED,
  'runner-changed': HubEventKind.RUNNER_CHANGED,
  'event-logged': HubEventKind.EVENT_LOGGED,
}, (raw) => ({ kind: 'unknown', raw }));

/** Translate a durable activity row into the same facts the live feed uses. */
export function translateActivityRow(row: ActivityView): ActivityFact {
  const { at, type, key, cause, kind, ...data } = row;
  const eventType = activityTypes(type);
  const raw = typeof eventType === 'string' ? {} : { raw: row };
  return { at: Date.parse(at), type: eventType, key, data: { ...data, ...translateCauseAndKind(eventType, cause, kind), key, ...raw } };
}
