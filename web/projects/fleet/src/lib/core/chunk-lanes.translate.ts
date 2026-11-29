import { openUnknown } from './open-vocabulary.domain';
import type { ChunkCountsView, ChunkStatus } from '../api/hub';
import { type KnownLaneStatus, type LaneChunk, type LaneCounts, type LaneStatus } from './chunk-lanes';
import { openLookup } from './open-lookup';

/** Translate the wire vocabulary while retaining a newer server's unrecognized spelling. */
export const laneStatus = openLookup<ChunkStatus, LaneStatus>({
  not_ready: 'not_ready',
  ready: 'ready',
  running: 'running',
  delivering: 'delivering',
  waiting_on_human: 'waiting_on_human',
  needs_human: 'needs_human',
  paused: 'paused',
  stopped: 'stopped',
  done: 'done',
}, openUnknown);

export function laneChunk(chunk: { readonly status: string; readonly terminal?: boolean }): LaneChunk {
  return { status: laneStatus(chunk.status), terminal: chunk.terminal };
}

export function laneCountInput(counts: ChunkCountsView): LaneCounts {
  const statuses: Record<KnownLaneStatus, number> = {
    not_ready: counts.not_ready, ready: counts.ready, running: counts.running, delivering: counts.delivering,
    waiting_on_human: counts.waiting_on_human, needs_human: counts.needs_human, paused: counts.paused,
    stopped: counts.stopped, done: counts.done,
  };
  return { statuses, terminal: counts.terminal, total: counts.total };
}
