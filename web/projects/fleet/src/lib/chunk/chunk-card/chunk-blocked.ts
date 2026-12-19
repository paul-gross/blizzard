import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import type { ChunkCardBlocked } from './chunk-card.model';
import { KitRef } from '../../kit/kit-ref';

/**
 * A chunk's blocked marking as one phrase in the warning role: `blocked by <ref> (<state>)`, the ref in gold, the
 * blocker's state as metadata. A count of several blockers stands in for the ref in bold, and is never gold. An empty
 * label reads `blocked` alone. One line, clipped with an ellipsis, and able to shrink inside a flex row; a host sets only
 * its typography or placement, through a rule on this element.
 *
 * Presentational only (`bzh:frontend-container-presentational`): its one input is the {@link ChunkCardBlocked} a card
 * view carries.
 */
@Component({
  selector: 'fleet-chunk-blocked',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitRef],
  templateUrl: './chunk-blocked.html',
  styleUrl: './chunk-blocked.css',
})
export class ChunkBlocked {
  readonly blocked = input.required<ChunkCardBlocked>();
}
