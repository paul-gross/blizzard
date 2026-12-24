import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';

import { KitMarkedName } from '../../kit/kit-marked-name';
import { FLEET_MARKS, type MarkOwner } from './fleet-marks';

/** One name with its owner's mark beside it, where it carries one — for a view with the room to show both. */
@Component({
  selector: 'fleet-marked-name',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMarkedName],
  templateUrl: './marked-name.html',
})
export class MarkedName {
  readonly owner = input.required<MarkOwner>();
  /** The owner's id; `null` where it is not known, which leaves the name alone. */
  readonly ownerId = input.required<string | null>();
  readonly name = input.required<string>();

  private readonly marks = inject(FLEET_MARKS);
  protected readonly mark = computed(() => this.marks()[this.owner()].get(this.ownerId() ?? '') ?? null);
}
