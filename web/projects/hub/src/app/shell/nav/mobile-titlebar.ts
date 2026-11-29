import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';
import { CdkMenuTrigger } from '@angular/cdk/menu';
import { RouterLink } from '@angular/router';
import { MobileTitlebar as FleetMobileTitlebar } from 'fleet/chrome/titlebar';
import { formatCost } from 'fleet/core';
import { KitMenuItem, KitMenuPanel } from 'fleet/kit/menu';
import { ViewportMenu } from 'fleet/viewport/menu';
import { KitSwatch, AppLink } from 'fleet/shell';

import type { FleetSpend } from '../../board/fleet-spend/fleet-spend.domain';
import { injectLensedProject } from '../../core/lensed-project';
import { LENS_PICKER_PATH, ProjectLens } from '../../core/project-lens';
import { TenantMenu } from './tenant-menu';
import { injectTenantSwitch } from './tenant-switch';

/**
 * The hub's mobile titlebar (mock screen C's `.appbar`,
 * `../../../docs/designs/mobile/core-flows.html`) — the app root's mobile
 * counterpart to the desktop {@link BoardHeader}/{@link AppNav} pair.
 *
 * A thin wrapper around the shared {@link FleetMobileTitlebar}. This
 * layer only supplies the hub's own live signal (`HubLiveUpdates`) and the
 * shell menu's panel — the appearance switcher (a CDK-menu
 * submenu), declared here rather than projected
 * because a `CdkMenu` cannot see items across an `<ng-content>` boundary.
 * No board/graphs tabs here; navigation lives in the
 * bottom {@link MobileTabBar}. The fleet component's default `testid`
 * (`'mobile-titlebar'`) is used as-is.
 *
 * Beside the wordmark the bar names the project lens — the lensed project, or All projects — and tapping it opens the
 * lens picker subscreen ({@link LensPicker}), the mobile counterpart of the desktop tab row's lens control, carrying
 * the view the board was on so the picker returns there. Mobile has no profile menu, so a caller with several
 * memberships finds the tenant switcher in the menu, the same {@link TenantMenu} submenu.
 */
@Component({
  selector: 'app-mobile-titlebar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkMenuTrigger, FleetMobileTitlebar, KitMenuItem, KitMenuPanel, KitSwatch, AppLink, RouterLink, TenantMenu, ViewportMenu],
  templateUrl: './mobile-titlebar.html',
  styleUrl: './mobile-titlebar.css',
})
export class MobileTitlebar {
  /** Whether the browser's connection verdict is `ok` — an open live stream and a successful health read (`app.ts`'s
   * `streamLive`), the same verdict the desktop titlebar's "Hub" cell is labelled from. */
  readonly live = input.required<boolean>();

  /** The fleet's spend-today read the desktop header's TODAY cell shows (`app.ts`'s `spendToday`), `null` before it
   * resolves — shown beside the live dot. */
  readonly spendToday = input<FleetSpend | null>(null);

  protected readonly formatCost = formatCost;

  /** The memberships and the switch the tenant submenu offers. */
  protected readonly tenants = injectTenantSwitch();

  /** The project the lens is on, which the bar names — `null` on All. */
  protected readonly lensed = injectLensedProject();

  protected readonly lensName = computed(() => this.lensed()?.name ?? 'All projects');

  /** The picker, kept under the lens the board is on through `appLink`. */
  protected readonly pickerLink = ['/', LENS_PICKER_PATH];

  /** The unlensed location the board is on, for the picker to return to and switch the lens from. */
  protected readonly fromView = inject(ProjectLens).source;
}
