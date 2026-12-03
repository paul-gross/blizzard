import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { compactRef } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitBadge, KitSwatch } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';

import { lifecycleTone } from '../../core/lifecycle-tone';
import type { ProjectMarker } from '../core/project-marker';

/** One row of the cadence list. */
export interface CadenceRowVm {
  /** What the row is selected and tracked by: its slug under a lens, its project plus slug on All. */
  readonly key: string;
  readonly id: string;
  readonly slug: string;
  readonly name: string;
  readonly retired: boolean;
  /** How many things stop the cadence's errands. */
  readonly attentionCount: number;
  /** The row's project, marked on All with several projects; absent otherwise. */
  readonly project?: ProjectMarker | null;
}

/**
 * The gardening cadence list — a selection list: each cadence's name, a badge when attention stops any of its errands,
 * and its slug beside its id's short ref. Presentational, no query injection.
 */
@Component({
  selector: 'app-cadence-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitBadge, KitSelectList, KitSelectRow, KitSwatch],
  templateUrl: './cadence-list.html',
  styleUrl: './cadence-list.css',
})
export class FleetCadenceList {
  readonly rows = input.required<readonly CadenceRowVm[]>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly selectedKey = input<string | null>(null);

  readonly cadencePick = output<string>();

  protected readonly lifecycleTone = lifecycleTone;
  protected readonly compactRef = compactRef;

  protected pick(key: string): void {
    this.cadencePick.emit(key);
  }
}
