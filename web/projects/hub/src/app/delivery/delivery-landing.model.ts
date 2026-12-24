import { type ChunkLanding, ENDED_LANE, landingCountLabel } from 'fleet/chunk-card';
import type { LaneStatus } from 'fleet/core';

import type { DeliveryChunk } from './delivery.domain';

/** Whether the chunk has landed with no repo left to land — a turn that landed with nothing to merge counts. */
export function fullyLanded(chunk: DeliveryChunk): boolean {
  return chunk.landed && chunk.landed_count >= chunk.landing_total;
}

/** A chunk that ended with a repo it never landed: the stopped glyph when stopped, else the neutral `Ended` one —
 * never the done check. */
export function endedIcon(chunk: DeliveryChunk): { readonly lane: string; readonly status: LaneStatus } {
  return chunk.laneStatus === 'stopped' ? { lane: 'done', status: 'stopped' } : { lane: ENDED_LANE, status: chunk.laneStatus };
}

/** A row's landing count: `partly landed 2 of 3` while delivering, `ended, landed 2 of 3` once it ended — `ended` alone
 * for one that ended with nothing landed. */
export function rowLandingLabel({ landing, ended }: { readonly landing: ChunkLanding | null; readonly ended: boolean }): string | null {
  if (!landing) return ended ? 'ended' : null;
  return `${ended ? 'ended, ' : 'partly '}${landingCountLabel(landing)}`;
}
