import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { legibleInk } from './kit-swatch-color';
import { KitTooltip } from './kit-tooltip';
import { KitUrgencyMark } from './kit-urgency-mark';

/** A named urgency with its configured color and optional mark. */
@Component({
  selector: 'fleet-kit-urgency-pill',
  imports: [KitTooltip, KitUrgencyMark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-urgency-pill.html',
  styleUrl: './kit-urgency-pill.css',
})
export class KitUrgencyPill {
  readonly name = input.required<string>();
  readonly color = input.required<string>();
  readonly emoji = input<string | null>(null);
  readonly iconUrl = input<string | null>(null);
  readonly description = input<string | null>(null);
  readonly focusable = input(true);
  protected readonly tip = computed(() => [this.name(), this.description()].filter(Boolean).join(' — '));
  protected readonly ink = computed(() => legibleInk(this.color()));
}
