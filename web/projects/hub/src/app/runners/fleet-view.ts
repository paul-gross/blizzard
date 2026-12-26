import { CdkDrag, CdkDropList, type CdkDragDrop } from '@angular/cdk/drag-drop';
import { ReorderGrip } from '../core/reorder-grip/reorder-grip';
import { NgTemplateOutlet } from '@angular/common';
import { HostMoveButtons } from './host-move-buttons';
import { hostMove, type HostMove } from './fleet-page.model';
import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';

import { MarkedName } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitMasterDetail,
  KitPanel,
  KitSectionHead,
  KitErrorLine,
} from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';
import type { FleetList, FleetSelection } from './fleet-page.model';
import { HostDetail } from './host-detail';
import type { HostOrigin } from './host-origin.model';
import { HostlessRunnerDetail } from './hostless-runner-detail';
import { RunnerInstanceDetail } from './runner-instance-detail';
import type { HostVerbEvent, HostVerbsVm } from './host-verbs.model';
import { NO_HOST_VERBS } from './host-verbs.model';
import type { RunnerRow } from './runner-rows.model';
import { StatusLight } from './status-light';

/**
 * The desktop Fleet tab's presentational half: host cards (then a "No host" group) beside
 * the selected host's, host-less runner's or hosted runner's detail. Fully controlled — the selection is the URL's, held by the
 * container; a pick only emits.
 */
@Component({
  selector: 'app-fleet-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkDrag, CdkDropList, ReorderGrip, HostMoveButtons, HostDetail, HostlessRunnerDetail, KitAsyncState, KitMasterDetail, KitPanel, KitSectionHead, KitSelectList, KitSelectRow, NgTemplateOutlet, RunnerInstanceDetail, StatusLight, KitErrorLine, MarkedName],
  templateUrl: './fleet-view.html',
  styleUrl: './fleet-view.css',
})
export class FleetView {
  readonly list = input.required<FleetList>();
  readonly selection = input<FleetSelection | null>(null);
  readonly selectedId = input<string | null>(null);
  readonly state = input.required<KitAsyncStateValue>();
  readonly hostOrigin = input<HostOrigin | null>(null);
  readonly canMove = input(false);
  readonly moving = input(false);
  readonly moveHost = output<HostMove>();
  protected readonly hostIds = computed(() => this.list().hosts.map((host) => host.id));
  readonly canPause = input(false);
  readonly pendingRunnerIds = input<readonly string[]>([]);
  readonly actionError = input<string | null>(null);
  readonly hostVerbs = input<HostVerbsVm>(NO_HOST_VERBS);

  protected readonly draggable = computed(() => this.canMove() && !this.moving() && this.hostIds().length > 1);

  protected dropped(event: CdkDragDrop<unknown, unknown, string>): void {
    if (!this.draggable() || !event.isPointerOverContainer) return;
    const ids = this.hostIds();
    if (ids[event.previousIndex] !== event.item.data) return;
    const move = hostMove(ids, event.previousIndex, event.currentIndex);
    if (move) this.moveHost.emit(move);
  }

  readonly pick = output<string>();
  readonly hostVerb = output<HostVerbEvent>();
  readonly togglePause = output<RunnerRow>();

  /** The detail panel's header: what kind of thing is open. */
  protected readonly detailLabel = computed(() => {
    const sel = this.selection();
    if (sel === null) return null;
    switch (sel.kind) {
      case 'host':
        return 'Host';
      case 'runner':
        return 'Runner · no host';
      case 'instance':
        return `Runner · ${sel.hostName}`;
      default:
        return 'Fleet';
    }
  });

  /** The detail panel's trailing header value: the open card's short ref. */
  protected readonly detailRef = computed(() => {
    const sel = this.selection();
    return sel === null || sel.kind === 'not-found' ? null : sel.ref;
  });

  protected isPausePending(row: RunnerRow): boolean {
    return this.pendingRunnerIds().includes(row.runner_id);
  }
}
