import { ChangeDetectionStrategy, Component, computed, effect, signal } from '@angular/core';
import { asyncState } from 'fleet/core';
import { KitAsyncState, KitErrorLine } from 'fleet/kit';

import { injectPanelDashboards, injectPanelRunners } from '../../core/panel-reads';
import { unreachableNotices } from '../../core/panel-reads.model';
import { hubLink } from '../../core/runner-health.model';
import type { FleetSummary } from '../../core/runner-status.domain';
import { hubSummary, latestFleetSummary } from './hub-panel.model';
import { HubPanelView } from './hub-panel-view';

/**
 * The board rail's hub panel — the hub this host's runners report to, read at a glance: its
 * endpoint and a link to its board, whether every runner reaches it and when one last did,
 * the hub's fleet counts once, and a line for each runner whose link needs the operator.
 * What each runner does on this host is the host panel's.
 *
 * The fleet counts are the hub's, the same through every runner, so they are read off the
 * first runner whose read succeeds and carries them, and latched: while none does — a hub
 * outage is a successful read carrying `fleet_summary: null` — the strip dims to its
 * last-known counts rather than blank.
 */
@Component({
  selector: 'app-hub-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitErrorLine, HubPanelView],
  templateUrl: './hub-panel.html',
  styleUrl: './hub-panel.css',
})
export class HubPanel {
  private readonly dashboards = injectPanelDashboards('all');

  private readonly runners = injectPanelRunners();

  /** One line per runner whose dashboard could not be read, so the badge and counts never pass for every runner's. */
  protected readonly unreachable = computed(() =>
    unreachableNotices(this.dashboards.unreachable(), this.runners.all(), this.dashboards.data(), this.dashboards.isError(), 'hub readings'),
  );

  protected readonly summary = computed(() => hubSummary(this.dashboards.data(), this.dashboards.unreachable()));

  /** The runners folded to the one badge, an unread one never counted as connected. */
  protected readonly link = computed(() => {
    const hub = this.summary();
    return hubLink(hub?.reachable ?? 0, hub?.total ?? 0, this.dashboards.unreachable().length);
  });

  /** The counts off the runners read now — an unread runner's earlier counts are last-known, never current. */
  private readonly currentFleet = computed<FleetSummary | null>(
    () => latestFleetSummary(this.dashboards.data(), this.dashboards.unreachable()),
  );

  private readonly latchedFleet = signal<FleetSummary | null>(null);
  private readonly latchFleet = effect(() => {
    const fleet = this.currentFleet();
    if (fleet !== null) this.latchedFleet.set(fleet);
  });

  protected readonly fleet = this.latchedFleet.asReadonly();

  /** No runner's read carries the counts now — the strip shows the last known, dimmed. */
  protected readonly fleetStale = computed(() => this.currentFleet() === null);

  protected readonly triadState = computed(() => asyncState(this.dashboards, this.summary() === null));
}
