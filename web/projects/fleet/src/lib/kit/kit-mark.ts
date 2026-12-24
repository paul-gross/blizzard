import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

/** A mark ready to draw: an emoji, or the URL of an image. */
export interface KitMarkValue {
  readonly emoji: string | null;
  readonly iconUrl: string | null;
}

/**
 * The mark of an urgency, host, runner, graph or node: its emoji, else its image, else nothing. Decorative either way —
 * the consumer renders or names what it marks beside it. Sized by `--kit-mark-size` (default `1em`), the one surface a
 * consumer reaches it through; the ink is the consumer's own `color`.
 */
@Component({
  selector: 'fleet-kit-mark',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-mark.html',
  styleUrl: './kit-mark.css',
})
export class KitMark {
  readonly emoji = input<string | null>(null);
  readonly iconUrl = input<string | null>(null);

  /** Emitted with the image's URL once the browser has decoded it. */
  readonly imageLoaded = output<string>();
}
