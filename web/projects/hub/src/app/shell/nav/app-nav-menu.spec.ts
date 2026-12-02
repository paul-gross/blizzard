import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';

import { AppNavMenu } from './app-nav-menu';

/** The CDK renders each menu into an overlay on `document.body`, outside the
 * fixture's own element. */
const inOverlay = (selector: string) => document.body.querySelector<HTMLElement>(selector);

describe('AppNavMenu', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [AppNavMenu],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it('lists Account settings first, then Log out and Appearance, with no tenant items', async () => {
    const fixture = TestBed.createComponent(AppNavMenu);
    await fixture.whenStable();
    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
    await fixture.whenStable();

    const items = [...document.body.querySelectorAll('[data-testid="app-nav-menu-panel"] fleet-kit-menu-item')];
    expect(items.map((item) => item.getAttribute('data-testid'))).toEqual(['nav-account', 'nav-logout', 'nav-appearance']);
    expect(inOverlay('[data-testid^="nav-tenant"]')).toBeNull();
  });

  it('reveals Log out and the Appearance submenu item once opened', async () => {
    const fixture = TestBed.createComponent(AppNavMenu);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
    await fixture.whenStable();

    expect(inOverlay('[data-testid="app-nav-menu-panel"] [data-testid="nav-logout"]')).not.toBeNull();
    expect(inOverlay('[data-testid="app-nav-menu-panel"] [data-testid="nav-appearance"]')).not.toBeNull();
    // The switcher is a submenu, so it stays closed until its own item is entered.
    expect(inOverlay('[data-testid="nav-appearance-panel"]')).toBeNull();
  });

  it('disables Log out while the logout is in flight', async () => {
    const fixture = TestBed.createComponent(AppNavMenu);
    fixture.componentRef.setInput('logoutPending', true);
    await fixture.whenStable();

    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
    await fixture.whenStable();

    expect(inOverlay('[data-testid="nav-logout"]')?.getAttribute('aria-disabled')).toBe('true');
  });

  it('opens the appearance switcher as a submenu of the profile menu (issue #161)', async () => {
    const fixture = TestBed.createComponent(AppNavMenu);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
    await fixture.whenStable();
    inOverlay('[data-testid="nav-appearance"]')?.click();
    await fixture.whenStable();

    expect(inOverlay('[data-testid="nav-appearance-panel"] [data-testid="viewport-menu-auto"]')).not.toBeNull();
    expect(inOverlay('[data-testid="nav-appearance-panel"] [data-testid="viewport-menu-mobile"]')).not.toBeNull();
    expect(inOverlay('[data-testid="nav-appearance-panel"] [data-testid="viewport-menu-desktop"]')).not.toBeNull();
    // The parent menu stays open behind it — a submenu, not a replacement.
    expect(inOverlay('[data-testid="app-nav-menu-panel"]')).not.toBeNull();
  });

  it('emits logout when the Log out entry is triggered', async () => {
    const fixture = TestBed.createComponent(AppNavMenu);
    const logout = vi.fn();
    fixture.componentInstance.logout.subscribe(logout);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
    await fixture.whenStable();
    inOverlay('[data-testid="nav-logout"]')?.click();

    expect(logout).toHaveBeenCalledTimes(1);
  });
});
