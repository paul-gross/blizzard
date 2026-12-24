import { compactRef, runnerDisplayName } from 'fleet/core';
import { HubChunkCauseKind, type HubChunkCause } from 'fleet/shell';
import { type LoggedEvent } from '../../core/live/hub-live-updates';

/** The words each known cause reads as. */
const CAUSE_WORDING: Readonly<Record<HubChunkCauseKind, string>> = {
  [HubChunkCauseKind.MINTED]: 'minted',
  [HubChunkCauseKind.PROMOTED]: 'promoted',
  [HubChunkCauseKind.DEMOTED]: 'demoted',
  [HubChunkCauseKind.GROUPED]: 'grouped',
  [HubChunkCauseKind.CLAIMED]: 'claimed',
  [HubChunkCauseKind.NODE_COMPLETED]: 'completed',
  [HubChunkCauseKind.MIGRATED]: 'migrated',
  [HubChunkCauseKind.DECISION_SUBMITTED]: 'decision-submitted',
  [HubChunkCauseKind.DECISION_RESOLVED]: 'decision-resolved',
  [HubChunkCauseKind.QUESTION_ASKED]: 'question-asked',
  [HubChunkCauseKind.QUESTION_ANSWERED]: 'question-answered',
  [HubChunkCauseKind.ESCALATED]: 'escalated',
  [HubChunkCauseKind.REQUEUED]: 'requeued',
  [HubChunkCauseKind.RESTARTED]: 'restarted',
  [HubChunkCauseKind.DETACHED]: 'detached',
  [HubChunkCauseKind.RELEASED]: 'released',
  [HubChunkCauseKind.PAUSED]: 'paused',
  [HubChunkCauseKind.RESUMED]: 'resumed',
  [HubChunkCauseKind.STOPPED]: 'stopped',
  [HubChunkCauseKind.COMPLETED]: 'completed',
  [HubChunkCauseKind.HUB_ADVANCED]: 'transitioned',
  [HubChunkCauseKind.DELETED]: 'deleted',
  [HubChunkCauseKind.EDITED]: 'edited',
};

/** A cause's wording: an unknown cause reads raw, an absent one as nothing. */
function causeWording(cause: HubChunkCause | null | undefined): string {
  if (typeof cause === 'string') return CAUSE_WORDING[cause];
  return cause?.raw ?? '';
}

/** A `chunk-changed` frame shaped into the Activity feed's two-line block. */
export interface ChunkChangeSummary {
  /** Line 1 — the chunk shortname and the fact's cause. */
  readonly transition: string;
  /** Line 2 — who acted: the person who paused or resumed the chunk, else the runner's
   * display name, e.g. `atlas/r-claude`, else, on a runnerless deletion, the deleting
   * actor; omitted otherwise. */
  readonly runner?: string;
}

/**
 * Shape a `chunk-changed` frame into the block row's two lines. The live frame's state
 * nodes may differ from this fact's transition endpoints.
 * `hostNames` resolves a runner id to its host.
 */
export function summarizeChunkChange(data: LoggedEvent['data'], hostNames: ReadonlyMap<string, string>): ChunkChangeSummary {
  const cause = causeWording(data.cause);
  const reason = data.cause === HubChunkCauseKind.RELEASED && data.reason ? ` (${data.reason})` : '';
  const moved = data.cause === HubChunkCauseKind.NODE_COMPLETED || data.cause === HubChunkCauseKind.HUB_ADVANCED;
  const edge = moved && data.transition_from && data.transition_to ? ` ${data.transition_from} → ${data.transition_to}` : '';
  const summary: ChunkChangeSummary = { transition: `${compactRef(data.chunk_id ?? '—')}${cause ? ` ${cause}` : ''}${edge}${reason}` };
  const personal = data.cause === HubChunkCauseKind.PAUSED || data.cause === HubChunkCauseKind.RESUMED;
  if (personal && data.by) return { ...summary, runner: data.by };
  if (data.runner_id) return { ...summary, runner: runnerDisplayName(data.runner_id, data.runner_name, hostNames.get(data.runner_id)) };
  if (data.cause === HubChunkCauseKind.DELETED && data.by) return { ...summary, runner: data.by };
  return summary;
}
