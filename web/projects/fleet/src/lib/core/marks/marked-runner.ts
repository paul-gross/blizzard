import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';

import { KitMarkedName } from '../../kit/kit-marked-name';
import { FLEET_MARKS } from './fleet-marks';

/**
 * A runner as a dense row names it — `host/name`, each by its mark where it carries one. Fills its consumer's flex
 * item: the host clips before the name, each to its own ellipsis, while the separator and a mark never clip.
 */
@Component({
  selector: 'fleet-marked-runner',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMarkedName],
  templateUrl: './marked-runner.html',
  styleUrl: './marked-runner.css',
})
export class MarkedRunner {
  readonly runnerId = input.required<string>();
  readonly name = input.required<string>();
  /** The host's name, or `null` where it is not told. */
  readonly host = input<string | null>(null);

  private readonly marks = inject(FLEET_MARKS);
  protected readonly mark = computed(() => this.marks().runner.get(this.runnerId()) ?? null);
  protected readonly hostMark = computed(() => this.marks().runnerHost.get(this.runnerId()) ?? null);
}
