import { type ChunkLanding, landingCountLabel } from 'fleet/chunk-card';

import type { DeliveryChunk } from './delivery.domain';

/** Whether the chunk has landed with no repo left to land — a turn that landed with nothing to merge counts. */
export function fullyLanded(chunk: DeliveryChunk): boolean {
  return chunk.landed && chunk.landed_count >= chunk.landing_total;
}

/** Listed with the delivered: nothing left to land, or ended (done or stopped) after a landing, leaving none to land. */
export function delivered(chunk: DeliveryChunk): boolean {
  return fullyLanded(chunk) || (chunk.landed && chunk.terminal);
}

/** A row's landing count: `partly landed 2 of 3` while delivering, `ended, landed 2 of 3` once it ended. */
export function rowLandingLabel({ landing, ended }: { readonly landing: ChunkLanding | null; readonly ended: boolean }): string | null {
  return landing ? `${ended ? 'ended, ' : 'partly '}${landingCountLabel(landing)}` : null;
}
