import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { type SubscriptionPace, SubscriptionPaceGroup } from 'fleet/host';
import { KitPanel } from 'fleet/kit';

/**
 * The "Subscription usage" panel of a Fleet detail: one pace group per subscription, two to a row
 * and one to a row at phone width. A detail whose runners report no subscription leaves it out.
 *
 * Presentational only.
 */
@Component({
  selector: 'app-runner-subscription-usage',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitPanel, SubscriptionPaceGroup],
  templateUrl: './runner-subscription-usage.html',
  styleUrl: './runner-subscription-usage.css',
})
export class RunnerSubscriptionUsage {
  readonly paces = input.required<readonly SubscriptionPace[]>();
  /** The test id of the pace groups, where a detail pins them. */
  readonly groupsTestid = input<string | null>(null);
}
