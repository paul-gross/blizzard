import {
  HubChunkCauseKind, HubEventKind, HubRunnerKind, type HubChunkCause, type HubEventData, type HubEventType, type HubRunnerChangeKind,
} from './hub-events.domain';
import { type ChunkChangeCause, type HubEventType as WireHubEventType, type RunnerChangeKind } from '../api/hub';
import { openLookup } from '../core/open-lookup';
import { openUnknown } from '../core/open-vocabulary.domain';

const kinds = openLookup<WireHubEventType, HubEventKind | null>({
  'chunk-changed': HubEventKind.CHUNK_CHANGED,
  'question-asked': HubEventKind.QUESTION_ASKED,
  'question-answered': HubEventKind.QUESTION_ANSWERED,
  'decision-opened': HubEventKind.DECISION_OPENED,
  'decision-resolved': HubEventKind.DECISION_RESOLVED,
  'queue-changed': HubEventKind.QUEUE_CHANGED,
  'runner-changed': HubEventKind.RUNNER_CHANGED,
  'host-changed': HubEventKind.HOST_CHANGED,
  'flow-changed': HubEventKind.FLOW_CHANGED,
  'garden-changed': HubEventKind.GARDEN_CHANGED,
  'event-logged': HubEventKind.EVENT_LOGGED,
}, () => null);
const chunkCauses = openLookup<ChunkChangeCause, HubChunkCause>({
  'minted': HubChunkCauseKind.MINTED,
  'promoted': HubChunkCauseKind.PROMOTED,
  'demoted': HubChunkCauseKind.DEMOTED,
  'grouped': HubChunkCauseKind.GROUPED,
  'claimed': HubChunkCauseKind.CLAIMED,
  'node-completed': HubChunkCauseKind.NODE_COMPLETED,
  'migrated': HubChunkCauseKind.MIGRATED,
  'decision-submitted': HubChunkCauseKind.DECISION_SUBMITTED,
  'decision-resolved': HubChunkCauseKind.DECISION_RESOLVED,
  'question-asked': HubChunkCauseKind.QUESTION_ASKED,
  'question-answered': HubChunkCauseKind.QUESTION_ANSWERED,
  'escalated': HubChunkCauseKind.ESCALATED,
  'requeued': HubChunkCauseKind.REQUEUED,
  'restarted': HubChunkCauseKind.RESTARTED,
  'detached': HubChunkCauseKind.DETACHED,
  'released': HubChunkCauseKind.RELEASED,
  'paused': HubChunkCauseKind.PAUSED,
  'resumed': HubChunkCauseKind.RESUMED,
  'stopped': HubChunkCauseKind.STOPPED,
  'completed': HubChunkCauseKind.COMPLETED,
  'hub-advanced': HubChunkCauseKind.HUB_ADVANCED,
  'deleted': HubChunkCauseKind.DELETED,
  'edited': HubChunkCauseKind.EDITED,
}, openUnknown);
const runnerKinds = openLookup<RunnerChangeKind, HubRunnerChangeKind>({
  'paused': HubRunnerKind.PAUSED,
  'resumed': HubRunnerKind.RESUMED,
  'locally-paused': HubRunnerKind.LOCALLY_PAUSED,
  'locally-resumed': HubRunnerKind.LOCALLY_RESUMED,
  'added': HubRunnerKind.ADDED,
  'registered': HubRunnerKind.REGISTERED,
  'heartbeat': HubRunnerKind.HEARTBEAT,
  'external-usage': HubRunnerKind.EXTERNAL_USAGE,
  'retired': HubRunnerKind.RETIRED,
  'reinstated': HubRunnerKind.REINSTATED,
  'token-revoked': HubRunnerKind.TOKEN_REVOKED,
}, openUnknown);

/** A chunk change's wire cause as the domain names it; an unlisted value is unknown, carrying it raw. */
export function translateChunkCause(raw: string): HubChunkCause {
  return chunkCauses(raw);
}
/** A runner change's wire kind as the domain names it; an unlisted value is unknown, carrying it raw. */
export function translateRunnerKind(raw: string): HubRunnerChangeKind {
  return runnerKinds(raw);
}
/** A payload's `cause` and `kind`: each is absent when passed `undefined`, and stays null when null. A runner change's
 * kind lands in `runner_kind`; every other event type keeps the open `kind`. */
export function translateCauseAndKind(
  type: HubEventType, cause: string | null | undefined, kind: string | null | undefined,
): Pick<HubEventData, 'cause' | 'runner_kind' | 'kind'> {
  const translated = cause === undefined ? {} : { cause: cause === null ? null : translateChunkCause(cause) };
  if (kind === undefined) return translated;
  if (type !== HubEventKind.RUNNER_CHANGED) return { ...translated, kind };
  return { ...translated, runner_kind: kind === null ? null : translateRunnerKind(kind) };
}
/** Every known wire name is subscribed; the table is exhaustive over the generated boundary. */
export const HUB_EVENT_TYPES: readonly string[] = kinds.keys;
export function translateHubEventType(type: string): HubEventType {
  return kinds(type) ?? openUnknown(type);
}
const fields = ['key', 'chunk_id', 'runner_id', 'runner_name', 'host_id', 'host_name', 'question_id', 'decision_id',
  'flow_id', 'submission_id', 'subject_id', 'project_id', 'graph_id', 'status', 'prev_status', 'node', 'prev_node', 'transition_from', 'transition_to',
  'by', 'reason', 'severity', 'outcome'] as const;

/** A frame value as an optional nullable string: anything else reads as absent. */
function nullableText(value: unknown): string | null | undefined {
  return typeof value === 'string' || value === null ? value : undefined;
}

/** Translate once at ingress; unknown frames retain their vocabulary and payload for diagnostics. */
export function translateHubEvent(type: string, raw: unknown): { type: HubEventType; data: HubEventData } | null {
  const kind = translateHubEventType(type);
  if (typeof kind !== 'string') return { type: kind, data: { raw } };
  if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const source = raw as Record<string, unknown>;
  const data: Record<string, string | boolean | null> = {};
  for (const field of fields) {
    const value = nullableText(source[field]);
    if (value !== undefined) data[field] = value;
  }
  if (typeof source['terminal'] === 'boolean') data['terminal'] = source['terminal'];
  return { type: kind, data: { ...(data as HubEventData), ...translateCauseAndKind(kind, nullableText(source['cause']), nullableText(source['kind'])) } };
}
