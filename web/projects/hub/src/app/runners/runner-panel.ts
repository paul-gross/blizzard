import { ChangeDetectionStrategy, Component, computed } from '@angular/core';

import { RunnerPanelView } from './runner-view';
import { injectRunnerRows } from './runner-rows';
import { injectConsolidatedSubscriptionsQuery } from '../core/subscriptions.query';

/**
 * The runner panel — the fleet at a glance in the board's right rail: its subscriptions' pace, one
 * compact row per registered runner, each linking to the Fleet tab where every detail and action
 * lives, and its environment pools.
 *
 * A container: it folds the registry + chunks reads via {@link injectRunnerRows} and renders the
 * presentational {@link RunnerPanelView}. Freshness: `EVENT_INVALIDATION_REGISTRY`
 * (`web/projects/hub/src/app/core/live/hub-live-updates.ts`).
 */
@Component({
  selector: 'app-runner-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [RunnerPanelView],
  templateUrl: './runner-panel.html',
})
export class RunnerPanel {
  private readonly runnerRows = injectRunnerRows();
  protected readonly rows = this.runnerRows.rows;
  protected readonly now = this.runnerRows.now;
  protected readonly cards = this.runnerRows.cards;
  protected readonly state = this.runnerRows.state;
  private readonly subscriptionsQuery = injectConsolidatedSubscriptionsQuery();
  protected readonly subscriptions = computed(() => this.subscriptionsQuery.data() ?? []);
}
