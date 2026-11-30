import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';

import { SubscriptionPaceGroup } from 'fleet/host';
import { KitBadge, KitButton, KitPanel } from 'fleet/kit';
import type { RunnerInstanceVm } from './fleet-page.model';
import { FleetRunnerRow } from './fleet-runner-row';
import { runnerLight, runnerTitleState } from './connection-status.model';
import { runnerSeenLabel, runnerSeenTag, runnerToggleHint, type RunnerRow } from './runner-rows.model';
import { StatusLight } from './status-light';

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
  imports: [FleetRunnerRow, KitBadge, KitButton, KitPanel, StatusLight, SubscriptionPaceGroup],
  templateUrl: './runner-instance-detail.html',
  styleUrls: ['./fleet-detail.css', './runner-instance-detail.css'],
})
export class RunnerInstanceDetail {
  readonly detail = input.required<RunnerInstanceVm>();
  readonly canPause = input(false);
  readonly pausePending = input(false);

  readonly togglePause = output<RunnerRow>();

  protected readonly seenLabel = runnerSeenLabel;
  protected readonly ageTag = runnerSeenTag;
  protected readonly toggleHint = runnerToggleHint;

  protected readonly light = computed(() => runnerLight(this.detail().row));

  protected readonly state = computed(() => runnerTitleState(this.detail().row));
}
