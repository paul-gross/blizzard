import { ChangeDetectionStrategy, Component, inject, input, output } from '@angular/core';
import { Router } from '@angular/router';
import { CdkMenuTrigger } from '@angular/cdk/menu';
import { KitAvatar } from 'fleet/kit';
import { KitMenu, KitMenuItem, KitMenuPanel } from 'fleet/kit/menu';
import { ViewportMenu } from 'fleet/viewport/menu';
import { AppLink } from 'fleet/shell';


/**
 * The desktop header bar's profile menu — the avatar-circle trigger holding `Account settings`, `Log out` and the
 * appearance switcher. Projected into the shared {@link BoardHeader}'s `[header-trailing]` slot by `App`
 * (`../app.ts`): content projection only reaches an element placed directly inside `<fleet-board-header>`. Route
 * navigation lives in the sidebar (`SideNav`), and the tenant switcher with it.
 *
 * Built on the kit's CDK-menu primitives: real menu semantics —
 * roving focus, arrow-key traversal, right/left into and out of the Appearance
 * submenu, `Escape` to close. The panel and its items are declared here rather
 * than projected into {@link KitMenu}, because `CdkMenu` finds its items by a
 * content query that does not cross an `<ng-content>` boundary; the Appearance
 * item likewise lives in this panel (only its submenu comes from the shared
 * {@link ViewportMenu}), so the parent menu can reach it by keyboard.
 *
 * `logout` re-emits unchanged for the app root's own mutation to own.
 */
@Component({
  selector: 'app-nav-menu',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkMenuTrigger, KitAvatar, KitMenu, KitMenuItem, KitMenuPanel, ViewportMenu],
  templateUrl: './app-nav-menu.html',
  styleUrl: './app-nav-menu.css',
  providers: [AppLink],
})
export class AppNavMenu {
  /** Whether the logout is in flight; disables the `Log out` item. */
  readonly logoutPending = input(false);

  /** Fired when `Log out` is triggered; the app root owns the mutation. */
  readonly logout = output<void>();

  private readonly router = inject(Router);
  private readonly appLink = inject(AppLink);

  /** Navigates to the signed-in user's account page, keeping the tenant/lens prefix. */
  protected openAccount(): void {
    void this.router.navigateByUrl(this.appLink.transform('/settings/account'));
  }
}
