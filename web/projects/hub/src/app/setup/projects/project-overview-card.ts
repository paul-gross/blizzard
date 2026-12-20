import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitAsyncState, KitDividedItem, KitDividedList, type KitAsyncStateValue, KitPanel } from 'fleet/kit';

import type { OverviewLineVm } from './project-overview.model';

/**
 * One card of a project's overview — a heading over the records it names (a serving runner) and
 * what each is, or a line saying there are none. Presentational.
 */
@Component({
  selector: 'app-project-overview-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitDividedItem, KitDividedList, KitPanel],
  templateUrl: './project-overview-card.html',
  styleUrl: './project-overview-card.css',
})
export class ProjectOverviewCard {
  readonly heading = input.required<string>();
  readonly lines = input.required<readonly OverviewLineVm[]>();
  /** What the lines rest on: they render once it is ready, and the card says it has none only once its reads settled empty. */
  readonly state = input<KitAsyncStateValue>('ready');
  /** What the card says with no records. */
  readonly none = input.required<string>();
  readonly testid = input.required<string>();
}
