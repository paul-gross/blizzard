import { ChangeDetectionStrategy, Component, type TemplateRef, computed, input, output, viewChild } from '@angular/core';

import { KitDividedItem, KitDividedList, type KitFact, KitFactList, KitPanel, KitSlotBar } from 'fleet/kit';
import type { RunnerDetailVm } from './fleet-page.model';
import { FleetRunnerRow } from './fleet-runner-row';
import { FleetTitleBar } from './fleet-title-bar';
import { RunnerSubscriptionUsage } from './runner-subscription-usage';
import { runnerLight, runnerTitleState } from './connection-status.model';
import { runnerSeenLabel, runnerSeenTag, type RunnerRow } from './runner-rows.model';

/**
 * The Fleet tab's right pane for a runner standing under no host — the host detail's shape
 * for a machine of one: the title bar, then its Workspace (with its env slots), its
 * Subscription usage, and the runner's own row. No host carries its pool or spend, so this
 * pane does.
 *
 * Presentational only: the container owns the permission, the pending set and the mutation.
 */
@Component({
  selector: 'app-hostless-runner-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitDividedItem, KitDividedList, FleetRunnerRow, FleetTitleBar, KitFactList, KitPanel, KitSlotBar, RunnerSubscriptionUsage],
  templateUrl: './hostless-runner-detail.html',
  styleUrls: ['./fleet-detail.css', './hostless-runner-detail.css'],
})
export class HostlessRunnerDetail {
  readonly detail = input.required<RunnerDetailVm>();
  readonly canPause = input(false);
  readonly pausePending = input(false);

  readonly togglePause = output<RunnerRow>();

  private readonly registered = viewChild.required<TemplateRef<unknown>>('registered');
  private readonly added = viewChild.required<TemplateRef<unknown>>('added');
  protected readonly facts = computed<readonly KitFact[]>(() => this.detail().facts.map((fact) => {
    if (fact.dateRole === 'registered') return { label: fact.label, testid: fact.testid, template: this.registered() };
    if (fact.dateRole === 'added') return { label: fact.label, testid: fact.testid, template: this.added() };
    return fact;
  }));
  protected factValue(role: 'registered' | 'added'): string | undefined {
    return this.detail().facts.find((fact) => fact.dateRole === role)?.value;
  }

  protected readonly seenLabel = runnerSeenLabel;
  protected readonly ageTag = runnerSeenTag;

  protected readonly reportText = computed(() => {
    const row = this.detail().row;
    return row.connection === 'never_connected' ? 'stands alone' : `${this.ageTag(row)} · stands alone`;
  });

  protected readonly light = computed(() => runnerLight(this.detail().row));

  protected readonly state = computed(() => runnerTitleState(this.detail().row));

  /** "1 / 2 slots" — only when the runner reported a capacity, so one registered by a
   * client that predates the field gets no misleading zero-slot bar. */
  protected readonly slotsLabel = computed(() => {
    const { used, env_capacity: capacity } = this.detail().row;
    return capacity === null || capacity === undefined ? null : `${used} / ${capacity} slots`;
  });
}
