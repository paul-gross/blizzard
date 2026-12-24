import { ChangeDetectionStrategy, Component, booleanAttribute, inject, input } from '@angular/core';

import { KitMarkedName } from '../../kit/kit-marked-name';
import { FLEET_MARKS } from './fleet-marks';
import type { NamePart } from './name-part';

/**
 * A line of names, each shown by its mark where it carries one: the mark in the name's place, or ahead of it with
 * {@link beside}. A name with no mark stays text, whatever the names around it carry. Runs inline in its consumer's
 * line, which governs the clipping and wrapping.
 */
@Component({
  selector: 'fleet-marked-names',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMarkedName],
  templateUrl: './marked-names.html',
})
export class MarkedNames {
  readonly parts = input.required<readonly NamePart[]>();
  readonly beside = input(false, { transform: booleanAttribute });

  protected readonly marks = inject(FLEET_MARKS);
}
