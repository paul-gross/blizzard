import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import type { ChunkCardBlocked } from './chunk-card.model';
import { KitRef } from '../../kit/kit-ref';

/**
 * A chunk's blocked marking as one phrase: `blocked by <ref> (<state>)`, the ref in amber, a count of several blockers in
 * bold, the blocker's state in label grey. An empty label reads `blocked` alone. One line, clipped with an ellipsis, and
 * able to shrink inside a flex row; a host sets only its typography or placement, through a rule on this element.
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
