import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { MarkedName, type MarkOwner } from 'fleet/core';
import { KitBadge, type Tone } from 'fleet/kit';
import type { ConnectionLight } from './connection-status.model';
import { StatusLight } from './status-light';

/**
 * The title bar the three Fleet details share: status light, name, ref, state, an optional report,
 * and the actions projected at the trailing edge.
 *
 * It keeps to one line, always: a long name clips first, then the report, while the light, ref,
 * state and actions keep their room.
 *
 * Exempt from `KitRecordHead` (`bzh:frontend-kit-floor`): the head wraps its name and actions at
 * narrow widths, and this bar must stay on one clipped line.
 *
 * Presentational only.
 */
@Component({
  selector: 'app-fleet-title-bar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, MarkedName, StatusLight],
  templateUrl: './fleet-title-bar.html',
  styleUrl: './fleet-title-bar.css',
})
export class FleetTitleBar {
  readonly light = input.required<ConnectionLight>();
  /** What the bar names, whose mark it shows beside the name — looked up by {@link refTitle}, the full id. */
  readonly owner = input.required<MarkOwner>();
  readonly name = input.required<string>();
  readonly nameTitle = input.required<string>();
  readonly ref = input.required<string>();
  readonly refTitle = input.required<string>();
  readonly state = input.required<{
    readonly label: string;
    readonly tone: Tone;
  }>();
  readonly report = input<string | null>(null);
  readonly reportTitle = input<string | null>(null);
}
