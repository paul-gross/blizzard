import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { BrandMark } from '../../core/design/brand-mark';

/**
 * The mobile appbar's frame (mock screen C's `.appbar`, `../../../docs/designs/mobile/core-flows.html`) — the brand
 * mark and wordmark, then three slots: an element marked `fleetMobileTitle` right after the wordmark, one marked
 * `fleetMobileStatus` after the spacer, and one marked `fleetMobileTrailing` at the end.
 * Presentational and menu-free, so an eager boot shell can wear the same frame {@link MobileTitlebar} composes.
 *
 * Its fill and bottom line read `--frame-bg` and `--frame-line`, defaulting to the brushed-metal titlebar gradient the
 * runner wears; the hub sets both for its flat frame.
 */
@Component({
  selector: 'fleet-mobile-appbar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [BrandMark],
  templateUrl: './mobile-appbar.html',
  styleUrl: './mobile-appbar.css',
})
export class MobileAppbar {
  /** The header's `data-testid`; none when unset. */
  readonly testid = input<string | null>(null);

  /** The header's accessible name; none when unset. */
  readonly label = input<string | null>(null);
}
