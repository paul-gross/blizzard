import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { compactRef } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitBadge } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';

import { lifecycleTone } from '../../core/lifecycle-tone';

/** One row of the cadence list. */
export interface CadenceRowVm {
  readonly id: string;
  readonly slug: string;
  readonly name: string;
  readonly retired: boolean;
  /** How many things stop the cadence's errands. */
  readonly attentionCount: number;
}

/**
 * The gardening cadence list — a selection list: each cadence's name, a badge when attention stops any of its errands,
 * and its slug beside its id's short ref. Presentational, no query injection.
 */
@Component({
  selector: 'app-cadence-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitBadge, KitSelectList, KitSelectRow],
  templateUrl: './cadence-list.html',
  styleUrl: './cadence-list.css',
})
export class FleetCadenceList {
  readonly rows = input.required<readonly CadenceRowVm[]>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly selectedSlug = input<string | null>(null);

  readonly cadencePick = output<string>();

  protected readonly lifecycleTone = lifecycleTone;
  protected readonly compactRef = compactRef;

  protected pick(slug: string): void {
    this.cadencePick.emit(slug);
  }
}
