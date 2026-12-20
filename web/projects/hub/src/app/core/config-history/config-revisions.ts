import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { FleetWhen } from 'fleet/core';
import { KitAsyncState, KitDividedItem, KitDividedList, type KitAsyncStateValue } from 'fleet/kit';

import { ConfigFieldDiff } from './config-field-diff';
import type { RevisionRowVm } from './config-history.model';

/**
 * A record's Revisions list — one entry per change, newest first: the revision, its op, when, who through which
 * door and under which apply, then each changed field's old → new value (initial values for a create). Presentational.
 */
@Component({
  selector: 'app-config-revisions',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigFieldDiff, FleetWhen, KitAsyncState, KitDividedItem, KitDividedList],
  templateUrl: './config-revisions.html',
  styleUrl: './config-revisions.css',
})
export class ConfigRevisions {
  readonly rows = input.required<readonly RevisionRowVm[]>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly testidPrefix = input.required<string>();
  /** Stamp each revision with its distance from now rather than the board's short stamp. */
  readonly relative = input(false);
  /** One line per revision naming the changed fields, rather than each field's old and new value. */
  readonly compact = input(false);
}
