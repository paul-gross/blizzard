import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { FleetWhen } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitBadge, KitSwatch } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';

import { lifecycleTone } from '../../core/lifecycle-tone';
import type { ProjectMarker } from '../core/project-marker';

/** One row of the scope list — slug and retired state; a scope has no id at all, the
 * slug *is* the id. */
export interface ScopeRowVm {
  /** What the row is selected and tracked by: its slug under a lens, its project plus slug on All. */
  readonly key: string;
  readonly slug: string;
  readonly description: string;
  readonly retired: boolean;
  /** When a run last swept the scope; `null` until the runs read answers. */
  readonly swept: ScopeSweptVm | null;
  /** The row's project, marked on All with several projects; absent otherwise. */
  readonly project?: ProjectMarker | null;
}

/** When a run in the runs window last swept a scope: `at` is that run's mint instant, `null` when the window holds no
 * sweep of it — then `notSwept` is what the scope shows instead. */
export interface ScopeSweptVm {
  readonly at: string | null;
  readonly notSwept: string;
}

/**
 * The gardening scope list — a selection list only: every scope's slug, its description and when a run last swept it,
 * retired ones marked as such, on `fleet-kit-select-row`. Presentational, no query injection.
 * Description editing and the retire/re-enable controls live in `FleetScopePanel`
 * now; this component only picks.
 */
@Component({
  selector: 'app-scope-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetWhen, KitAsyncState, KitBadge, KitSelectList, KitSelectRow, KitSwatch],
  templateUrl: './scope-list.html',
  styleUrl: './scope-list.css',
})
export class FleetScopeList {
  readonly rows = input.required<readonly ScopeRowVm[]>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly selectedKey = input<string | null>(null);

  readonly scopePick = output<string>();

  /** The lifecycle badge's tone, from the hub's one lifecycle owner. */
  protected readonly lifecycleTone = lifecycleTone;

  protected pick(key: string): void {
    this.scopePick.emit(key);
  }
}
