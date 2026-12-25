import { ChangeDetectionStrategy, Component, booleanAttribute, computed, inject, input, viewChildren } from '@angular/core';
import type { KitMarkValue } from '../../kit/kit-mark';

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
  host: { '[class.drawn]': 'drawn()' },
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMarkedName],
  templateUrl: './marked-names.html',
})
export class MarkedNames {
  readonly parts = input.required<readonly NamePart[]>();
  readonly beside = input(false, { transform: booleanAttribute });

  protected readonly marks = inject(FLEET_MARKS);

  protected markFor({ of, fallback }: NamePart): KitMarkValue | null {
    const marks = this.marks();
    return (of && marks[of.owner].get(of.id)) ?? (fallback && marks[fallback.owner].get(fallback.id)) ?? null;
  }

  private readonly names = viewChildren(KitMarkedName);
  /** Whether every name on the line is drawn as its mark, carried to the host as `drawn`. */
  private readonly drawn = computed(() => this.names().length > 0 && this.names().every((name) => name.alone()));
}
