import { Injectable, type Signal, signal } from '@angular/core';

/** localStorage key the sidebar's rail state is persisted under: `'1'` collapsed, `'0'` expanded. */
export const SIDE_NAV_COLLAPSED_KEY = 'blizzard.sideNav.collapsed';

/** Read the persisted rail state, falling back to expanded when localStorage is unavailable (private browsing,
 * disabled storage) rather than throwing during construction. */
function readCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDE_NAV_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

/**
 * Whether the desktop sidebar is collapsed to its icon rail — the one owner of that state, read by `SideNav` and by
 * the boot skeleton in `App`, so the loading chrome opens at the live sidebar's width.
 */
@Injectable({ providedIn: 'root' })
export class SideNavState {
  private readonly state = signal(readCollapsed());

  readonly collapsed: Signal<boolean> = this.state.asReadonly();

  /** Flip the rail and persist it; a storage failure keeps the flip in memory for this session. */
  toggle(): void {
    this.state.update((value) => !value);
    try {
      localStorage.setItem(SIDE_NAV_COLLAPSED_KEY, this.state() ? '1' : '0');
    } catch {
      // Private browsing or disabled storage: in memory only.
    }
  }
}
