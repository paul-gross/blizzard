import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/**
 * An urgency's decorative mark: its emoji, else its image, else nothing. Decorative either way — the urgency's
 * name is always rendered or named beside it by the consumer. Sized by `--urgency-mark-size` (default `1em`), the
 * one surface a consumer reaches it through; the ink is the consumer's own `color`.
 */
@Component({
  selector: 'fleet-kit-urgency-mark',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-urgency-mark.html',
  styleUrl: './kit-urgency-mark.css',
})
export class KitUrgencyMark {
  readonly emoji = input<string | null>(null);
  readonly iconUrl = input<string | null>(null);
}
