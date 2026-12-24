import { type ChunkLanding, landingCountLabel } from 'fleet/chunk-card';
import type { LaneStatus } from 'fleet/core';

import type { DeliveryChunk } from './delivery.domain';

/** Whether the chunk has landed with no repo left to land — a turn that landed with nothing to merge counts. */
export function fullyLanded(chunk: DeliveryChunk): boolean {
  return chunk.landed && chunk.landed_count >= chunk.landing_total;
}

/** A chunk that ended with a repo it never landed: the stopped glyph when stopped, else the inert stack — never the
 * done check. */
export function endedIcon(chunk: DeliveryChunk): { readonly lane: string; readonly status: LaneStatus } {
  return chunk.laneStatus === 'stopped' ? { lane: 'done', status: 'stopped' } : { lane: 'notready', status: chunk.laneStatus };
}

/** A row's landing count: `partly landed 2 of 3` while delivering, `ended, landed 2 of 3` once it ended. */
export function rowLandingLabel({ landing, ended }: { readonly landing: ChunkLanding | null; readonly ended: boolean }): string | null {
  return landing ? `${ended ? 'ended, ' : 'partly '}${landingCountLabel(landing)}` : null;
}
