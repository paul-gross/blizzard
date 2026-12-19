import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import type { FieldDiffRowVm } from './config-field-diff.model';

/** A field diff — one `field  old → new` row per changed field. Presentational. */
@Component({
  selector: 'app-config-field-diff',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './config-field-diff.html',
  styleUrl: './config-field-diff.css',
})
export class ConfigFieldDiff {
  readonly rows = input.required<readonly FieldDiffRowVm[]>();
  /** Draws only each field's new value, for a change that brought the record into being. */
  readonly created = input(false);
  readonly testid = input<string | null>(null);
}
