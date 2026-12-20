import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';

import { KitDividedItem, KitDividedList, KitButton, KitPanel } from 'fleet/kit';
import type { RunnerInstanceVm } from './fleet-page.model';
import { FleetRunnerRow } from './fleet-runner-row';
import { FleetTitleBar } from './fleet-title-bar';
import { RunnerSubscriptionUsage } from './runner-subscription-usage';
import { runnerLight, runnerTitleState } from './connection-status.model';
import { runnerSeenLabel, runnerSeenTag, runnerToggleHint, type RunnerRow } from './runner-rows.model';

/**
 * The Fleet tab's view of one runner standing under a host: its title bar with the hub
 * pause/resume, its own Subscription usage, and its row. The host's connection and workspaces
 * stay on the host's detail.
 *
 * Presentational only: the container owns the permission, the pending set and the mutation.
 */
@Component({
  selector: 'app-runner-instance-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitDividedItem, KitDividedList, FleetRunnerRow, FleetTitleBar, KitButton, KitPanel, RunnerSubscriptionUsage],
  templateUrl: './runner-instance-detail.html',
  styleUrl: './fleet-detail.css',
})
export class RunnerInstanceDetail {
  readonly detail = input.required<RunnerInstanceVm>();
  readonly canPause = input(false);
  readonly pausePending = input(false);

  readonly togglePause = output<RunnerRow>();

  protected readonly seenLabel = runnerSeenLabel;
  protected readonly ageTag = runnerSeenTag;
  protected readonly toggleHint = runnerToggleHint;

  protected readonly reportText = computed(() => {
    const { row, hostName } = this.detail();
    return row.connection === 'never_connected' ? `on ${hostName}` : `${this.ageTag(row)} · on ${hostName}`;
  });

  protected readonly light = computed(() => runnerLight(this.detail().row));

  protected readonly state = computed(() => runnerTitleState(this.detail().row));
}
