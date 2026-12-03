import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { compactRef } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitBadge, KitSwatch } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';

import { lifecycleTone } from '../../core/lifecycle-tone';
import type { ProjectMarker } from '../core/project-marker';

/** One row of the routine list — just enough to pick a routine. Selection keys on
 * `key` (the routine's immutable slug, with its project on All), not `routineId`; `name` is what it reads as.
 * `routineId` renders as its own compact ref. */
export interface RoutineListRowVm {
  /** What the row is selected by: its slug under a lens, its project plus slug on All. */
  readonly key: string;
  readonly routineId: string;
  readonly slug: string;
  readonly name: string;
  readonly graphName: string;
  /** Whether the routine's effective graph has no effective mint. */
  readonly blocked: boolean;
  /** Whether the routine's own retire/enable brake reads retired. */
  readonly retired: boolean;
  /** Whether a chore on an enabled cadence keeps the routine — else it runs only when started. `null` while the
   * cadences read is pending or failed: the row carries no label. */
  readonly kept: boolean | null;
  /** The row's project, marked on All with several projects; absent otherwise. */
  readonly project?: ProjectMarker | null;
}

/**
 * The gardening routine panel's routine list — presentational only, no query
 * injection. Renders the rows it is handed on `fleet-kit-select-row`, highlights
 * `selectedKey`, and emits a `routinePick` event on a row click; the container
 * owns what "selected" then does.
 */
@Component({
  selector: 'app-routine-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitBadge, KitSelectList, KitSelectRow, KitSwatch],
  templateUrl: './routine-list.html',
  styleUrl: './routine-list.css',
})
export class FleetRoutineList {
  readonly rows = input.required<readonly RoutineListRowVm[]>();
  readonly selectedKey = input<string | null>(null);
  readonly state = input.required<KitAsyncStateValue>();

  /** Named `routinePick`, not `select` — `@angular-eslint/no-output-native` forbids an
   * output shadowing the native DOM `select` event. */
  readonly routinePick = output<string>();

  protected readonly compactRef = compactRef;

  /** The lifecycle badge's tone, from the hub's one lifecycle owner. */
  protected readonly lifecycleTone = lifecycleTone;

  protected pick(key: string): void {
    this.routinePick.emit(key);
  }
}
