import { ChangeDetectionStrategy, Component, HostListener, computed, inject, input, output } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { NgTemplateOutlet } from '@angular/common';
import { NavigationEnd, Router, RouterLink, RouterLinkActive } from '@angular/router';
import { filter, map } from 'rxjs';

import { AppLink } from 'fleet/shell';

import type { NavAccess } from '../../core/auth/nav-access.model';
import type { Membership } from '../../core/auth/session.domain';
import { SETTINGS_ENTRY, SETUP_ENTRY, SIDEBAR_ENTRIES, type SideNavEntry, settingsEntryFor } from './navigation.model';
import type { NavOption } from './nav-switcher.model';
import { NavSwitcher } from './nav-switcher';
import type { LensChoice } from './project-lens.model';
import { SideNavBrand } from './side-nav-brand';
import { SideNavState } from './side-nav-state';

const NO_ACCESS: NavAccess = { setup: false, hubSettings: false, members: false };

/**
 * The desktop shell's full-height left sidebar: the brand on top, then the tenant switcher stacked over the project
 * lens, the route entries in one flat list (an active area's sub-routes nested under it) with Setup after them for
 * callers {@link NavAccess} lets in, and Settings pinned to the bottom with the collapse toggle. Collapses to an icon
 * rail, where each entry's label shows as a flyout on hover or keyboard focus; the state is {@link SideNavState}'s,
 * and Ctrl+`[` toggles it outside text fields — on every platform, since Cmd+`[` is the browser's Back on macOS.
 *
 * Presentational over the shell's data: the memberships, the lens choices and the access flags come in from `App`,
 * and a choice goes back out through {@link tenantChoose} or {@link lensChoose}.
 */
@Component({
  selector: 'app-side-nav',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgTemplateOutlet, RouterLink, RouterLinkActive, AppLink, NavSwitcher, SideNavBrand],
  templateUrl: './side-nav.html',
  styleUrl: './side-nav.css',
  providers: [AppLink],
  host: { '[class.collapsed]': 'collapsed()' },
})
export class SideNav {
  protected readonly entries = SIDEBAR_ENTRIES;
  protected readonly setup = SETUP_ENTRY;

  private readonly router = inject(Router);
  private readonly appLink = inject(AppLink);
  private readonly state = inject(SideNavState);
  private readonly url = toSignal(
    this.router.events.pipe(filter((event) => event instanceof NavigationEnd), map(() => this.router.url)),
    { initialValue: this.router.url },
  );
  /** Keys of the entries holding the current URL: an entry's own route subtree, or for a `matchSubs` entry only its
   * sub-routes' subtrees. */
  private readonly activeKeys = computed(() => {
    this.url();
    const holds = (route: string) =>
      this.router.isActive(this.appLink.transform(route), {
        paths: 'subset', queryParams: 'ignored', fragment: 'ignored', matrixParams: 'ignored',
      });
    const keys = new Set<string>();
    for (const entry of [...SIDEBAR_ENTRIES, SETUP_ENTRY, SETTINGS_ENTRY]) {
      if (entry.matchSubs ? entry.subs?.some((sub) => holds(sub.route)) : holds(entry.route)) keys.add(entry.key);
    }
    return keys;
  });

  /** The caller's memberships; with one, the tenant box is plain. */
  readonly memberships = input<readonly Membership[]>([]);
  /** The tenant the board is in. */
  readonly tenantId = input<string | null>(null);
  /** Which configuration surfaces the caller reaches. */
  readonly access = input<NavAccess>(NO_ACCESS);
  readonly lensChoices = input<readonly LensChoice[]>([]);
  /** The project the lens is on, `null` on All — where a doorway entry such as Gardening lists no subs. */
  readonly lensCurrent = input<string | null>(null);
  readonly lensChoose = output<string | null>();
  readonly tenantChoose = output<string>();

  protected readonly collapsed = this.state.collapsed;
  protected readonly settings = computed(() => settingsEntryFor(this.access()));
  protected readonly tenantOptions = computed<readonly NavOption[]>(() =>
    this.memberships().map((membership) => ({ id: membership.tenant_id, label: membership.name })),
  );
  protected readonly lensOptions = computed<readonly NavOption[]>(() =>
    this.lensChoices().map((choice) => ({
      id: choice.slug,
      label: choice.slug === null ? 'All projects' : choice.label,
      color: choice.color,
    })),
  );

  protected isActive(entry: SideNavEntry): boolean {
    return this.activeKeys().has(entry.key);
  }

  protected toggle(): void {
    this.state.toggle();
  }

  protected onTenant(id: string | null): void {
    if (id !== null) this.tenantChoose.emit(id);
  }

  @HostListener('document:keydown', ['$event'])
  protected onKey(event: KeyboardEvent): void {
    if (event.key !== '[' || !event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const target = event.target as HTMLElement | null;
    if (target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
    event.preventDefault();
    this.toggle();
  }
}
