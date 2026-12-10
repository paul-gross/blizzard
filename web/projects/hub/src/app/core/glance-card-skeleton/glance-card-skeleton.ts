import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { KitSkeleton } from 'fleet/kit';

/**
 * A glance card's loading stand-in, laid out as a glance list card is: the lane icon's track
 * beside the work, which stacks the ref and id pair, the title rows, and the meta pair — so a
 * list filling in keeps its shape rather than jumping.
 *
 * Presentational, inputs only: how many title rows to draw, and whether the step-node strip the
 * board's glance shows sits between the title and the meta.
 */
@Component({
  selector: 'app-glance-card-skeleton',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitSkeleton],
  templateUrl: './glance-card-skeleton.html',
  styleUrl: './glance-card-skeleton.css',
  host: { 'aria-hidden': 'true' },
})
export class GlanceCardSkeleton {
  /** How many title rows to draw. */
  readonly rows = input(1);

  /** Whether to draw the step-node strip under the title. */
  readonly nodes = input(false);

  protected readonly nodeIndexes = [0, 1, 2, 3, 4];
}
