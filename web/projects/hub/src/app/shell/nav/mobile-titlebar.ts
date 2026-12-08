import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';
import { CdkMenuTrigger } from '@angular/cdk/menu';
import { Router, RouterLink } from '@angular/router';
import { MobileTitlebar as FleetMobileTitlebar } from 'fleet/chrome/titlebar';
import { formatCost } from 'fleet/core';
import { KitMenuItem, KitMenuPanel } from 'fleet/kit/menu';
import { ViewportMenu } from 'fleet/viewport/menu';
import { KitSwatch, AppLink } from 'fleet/shell';

import type { FleetSpend } from '../../board/fleet-spend/fleet-spend.domain';
import { injectLensedProject } from '../../core/lensed-project';
import { LENS_PICKER_PATH, ProjectLens } from '../../core/project-lens';
import { TenantMenu } from './tenant-menu';
import { injectTenantSwitch } from '../../core/auth/tenant-switch';
import type { NavAccess } from '../../core/auth/nav-access.model';
import { SETUP_ENTRY } from './navigation.model';

/**
 * The hub's mobile titlebar (mock screen C's `.appbar`,
 * `../../../docs/designs/mobile/core-flows.html`) — the app root's mobile
 * counterpart to the desktop {@link BoardHeader} bar and `SideNav`.
 *
 * A wrapper around the shared {@link FleetMobileTitlebar}. This layer passes the
 * hub's {@link live} input through, supplies the project-lens link and the
 * spend-today readout, and declares the shell menu's panel — its appearance
 * switcher a CDK-menu submenu, declared here rather than projected because a
 * `CdkMenu` cannot see items across an `<ng-content>` boundary.
 * No board/graphs tabs here; navigation lives in the
 * bottom {@link MobileTabBar}. The fleet component's default `testid`
 * (`'mobile-titlebar'`) is used as-is.
 *
 * Beside the wordmark the bar names the project lens — the lensed project, or All projects — and tapping it opens the
 * lens picker subscreen ({@link LensPicker}), the mobile counterpart of the desktop tab row's lens control, carrying
 * the view the board was on so the picker returns there. Mobile has no profile menu, so a caller with several
 * memberships finds the tenant switcher in the menu, the same {@link TenantMenu} submenu. The menu also opens
 * Settings (the account page first) and, for callers {@link NavAccess} lets in, Setup — the sidebar's bottom entries.
 */
@Component({
  selector: 'app-mobile-titlebar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkMenuTrigger, FleetMobileTitlebar, KitMenuItem, KitMenuPanel, KitSwatch, AppLink, RouterLink, TenantMenu, ViewportMenu],
  templateUrl: './mobile-titlebar.html',
  styleUrl: './mobile-titlebar.css',
  providers: [AppLink],
})
export class MobileTitlebar {
  /** Whether the browser's connection to the hub is good: the live stream open and the health read succeeding. */
  readonly live = input.required<boolean>();

  /** The fleet's spend-today read the desktop header's TODAY cell shows (`app.ts`'s `spendToday`), `null` before it
   * resolves — shown beside the live dot. */
  readonly spendToday = input<FleetSpend | null>(null);

  /** Which configuration surfaces the caller reaches; gates the menu's Setup item. */
  readonly access = input<NavAccess>({ setup: false, hubSettings: false, members: false });

  protected readonly formatCost = formatCost;

  protected readonly setupRoute = SETUP_ENTRY.route;

  private readonly router = inject(Router);
  private readonly appLink = inject(AppLink);

  /** Navigates to `route`, kept under the lens the board is on. */
  protected open(route: string): void {
    void this.router.navigateByUrl(this.appLink.transform(route));
  }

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
