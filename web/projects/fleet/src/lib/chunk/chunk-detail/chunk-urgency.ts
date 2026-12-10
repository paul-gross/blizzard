import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import type { Urgency, UrgencyReference } from '../../core/urgency/urgency.domain';
import { legibleInk } from '../../kit/kit-swatch-color';
import { KitUrgencyMark } from '../../kit/kit-urgency-mark';
import type { ChunkControl } from './chunk-control';

@Component({
  selector: 'fleet-chunk-urgency',
  imports: [KitUrgencyMark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './chunk-urgency.html',
  styleUrl: './chunk-urgency.css',
})
export class ChunkUrgency {
  readonly urgency = input.required<UrgencyReference | null>();
  readonly control = input<ChunkControl | null>(null);
  readonly banner = input(false);
  readonly bannerLayout = input<'desktop' | 'mobile'>('desktop');
  readonly resolvedUrgency = input<Urgency | null>(null);
  /** The banner's image mark, read by the host; shown only in banner mode when the urgency has no emoji. */
  readonly iconUrl = input<string | null>(null);
  protected readonly legibleInk = legibleInk;
  protected readonly selected = computed(() => this.control()?.urgency?.values().find((u) => u.id === this.urgency()?.id) ?? this.resolvedUrgency());
}
