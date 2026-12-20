import { ChangeDetectionStrategy, Component, TemplateRef, computed, input } from '@angular/core';

import { KitBeacon } from '../../kit/kit-beacon';
import { KitMenu } from '../../kit/kit-menu';
import type { ProductRole } from '../../core/product';
import { MobileAppbar } from './mobile-appbar';

/**
 * The generic mobile titlebar — {@link MobileAppbar}'s frame (the brand mark +
 * wordmark) wearing an optional caption beside them, a live dot, and a buried
 * `⋮` overflow menu, for a mobile shell.
 * Presentational only — the `live` boolean and the menu's panel are the
 * consumer's own concern; this component owns only the titlebar chrome.
 *
 * The menu's contents arrive as a {@link TemplateRef} rather than as projected
 * content, per {@link KitMenu}'s contract.
 *
 * `testid` roots the handles this component renders itself (`${testid}`,
 * `${testid}-livedot`, `${testid}-menu`) (`bzh:frontend-kit`'s globally-unique
 * handle rule), plus the caption (`${testid}-caption`) and detail (`${testid}-detail`).
 * The panel's own handle belongs to whoever declares the panel.
 *
 * An element marked `fleetMobileTitle` is projected right after the wordmark — the hub's tappable project lens —
 * and one marked `fleetMobileStatus` just before the live dot, such as the hub's spend today.
 *
 * Its fill and bottom line are the appbar's, read from `--frame-bg` and `--frame-line`.
 */
@Component({
  selector: 'fleet-mobile-titlebar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBeacon, KitMenu, MobileAppbar],
  templateUrl: './mobile-titlebar.html',
  styleUrl: './mobile-titlebar.css',
})
export class MobileTitlebar {
  /** Whether the live dot is lit, by whatever connection the consumer reports on. */
  readonly live = input.required<boolean>();

  /** The overflow menu's panel — the `<ng-template>` holding a
   * `fleet-kit-menu-panel` and its items, declared in the consumer's own view. */
  readonly menu = input.required<TemplateRef<unknown>>();

  /** Which half of the product this titlebar tops. */
  readonly productRole = input<ProductRole>('hub');

  /** The root header's `data-testid`; every other handle this component
   * renders derives from it. Defaults to the hub's existing `mobile-titlebar`. */
  readonly testid = input('mobile-titlebar');

  /** A short line beside the wordmark — the hub names the tenant the board is in — truncated to the room the titlebar
   * leaves it, its full text on hover. Empty renders nothing. */
  readonly caption = input('');

  /** A second short line after the caption — the hub names the project its lens is on — truncated like the caption,
   * its full text on hover. Empty renders nothing. */
  readonly detail = input('');

  protected readonly captionTestid = computed(() => `${this.testid()}-caption`);
  protected readonly detailTestid = computed(() => `${this.testid()}-detail`);

  protected readonly livedotTestid = computed(() => `${this.testid()}-livedot`);
  protected readonly menuTestid = computed(() => `${this.testid()}-menu`);
}
