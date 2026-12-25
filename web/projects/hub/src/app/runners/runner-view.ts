import { HostMoveButtons } from './host-move-buttons';
import type { HostMove } from './fleet-page.model';
import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { RouterLink } from '@angular/router';
import { MarkedName, openWord } from 'fleet/core';

import { SubscriptionBlocks } from 'fleet/host';
import {
  KitAsyncState,
  KitDividedItem,
  KitDividedList,
  type KitAsyncStateValue,
  KitButton,
  KitErrorLine,
  KitGlyph,
  KitLink,
  KitPanel,
  KitSkeleton,
  KitSlotBar,
} from 'fleet/kit';
import { AppLink } from 'fleet/shell';
import type { ConsolidatedSubscription } from '../core/subscriptions.domain';
import { groupHostRows, type HostCard } from './host-rows.model';
import { railVm } from './runner-rail.model';
import { localPauseHint, runnerSeenLabel, runnerSeenTag, runnerToggleHint, type RunnerRow } from './runner-rows.model';
import { StatusLight } from './status-light';

/**
 * The board rail's runner panel — the presentational half, most important first: a pace line per
 * distinct subscription, then one group per host under its heading — its compact runner rows (light,
 * name, pause glyphs and last contact; its agents per project), each name a link to the Fleet tab,
 * which owns every detail and action, then an environment strip per pool — the host-less last. Where its host grants the hub brake
 * (`canPause`, the phone's Fleet tab), each runner also carries a full-width pause/resume
 * toggle. Renders exactly the rows it is handed; injects no query or mutation, so a spec drives
 * it with plain inputs.
 */
@Component({
  selector: 'app-runner-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [HostMoveButtons, NgTemplateOutlet, KitAsyncState, KitDividedItem, KitDividedList, KitButton, KitGlyph, KitPanel, KitSkeleton, KitSlotBar, AppLink, RouterLink, StatusLight, SubscriptionBlocks, KitErrorLine, KitLink, MarkedName],
  templateUrl: './runner-view.html',
  styleUrl: './runner-view.css',
})
export class RunnerPanelView {
  readonly mobileOverview = input(false);
  readonly chunksState = input<KitAsyncStateValue>('ready');
  readonly chunksError = input(false);
  /** The registry rows to render — each runner plus its pre-folded claims. */
  readonly rows = input.required<readonly RunnerRow[]>();

  /** The host cards the rows group under; each of their workspaces draws an environment strip, and
   * their subscriptions the pace lines. */
  readonly cards = input<readonly HostCard[]>([]);

  /** The tenant's subscriptions consolidated by account fingerprint — the pace lines fold to one per entry. */
  readonly subscriptions = input<readonly ConsolidatedSubscription[]>([]);

  /** The registry query's async state — loading/error withhold the empty copy until the read resolves. */
  readonly state = input.required<KitAsyncStateValue>();

  /** Whether each runner carries the hub pause/resume toggle — withheld for an identity without
   * `runner:pause` (admin-tier), and on the board rail, which leaves every action to the Fleet tab. */
  readonly canMove = input(false);
  readonly moving = input(false);
  readonly moveHost = output<HostMove>();
  protected readonly hostIds = computed(() => this.cards().map((card) => card.hostId));
  readonly canPause = input(false);

  /** The runner ids with a pause/resume currently in flight — only those rows' toggles disable. */
  readonly pendingRunnerIds = input<readonly string[]>([]);

  /** The host's last pause/resume failure, or `null` — a visible notice above the runners. */
  readonly actionError = input<string | null>(null);

  /** Emitted with the row to flip the **hub** brake on. */
  readonly togglePause = output<RunnerRow>();

  /** The registry clock a consolidated subscription line's reading ages against. */
  readonly now = input.required<number>();

  protected readonly rail = computed(() => railVm(groupHostRows(this.rows(), this.cards()), this.subscriptions(), this.now(), this.mobileOverview()));

  protected readonly localPauseHint = localPauseHint;

  protected readonly toggleHint = runnerToggleHint;

  protected readonly seenLabel = runnerSeenLabel;

  protected readonly seenTag = runnerSeenTag;

  /** A connection as its row's data attribute names it. */
  protected readonly connectionWord = openWord;
}
