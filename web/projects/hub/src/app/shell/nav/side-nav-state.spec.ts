import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';

import { SIDE_NAV_COLLAPSED_KEY, SideNavState } from './side-nav-state';

describe('SideNavState', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  it('opens expanded with nothing stored, and collapsed when the stored value says so', () => {
    expect(TestBed.inject(SideNavState).collapsed()).toBe(false);
    TestBed.resetTestingModule();
    localStorage.setItem(SIDE_NAV_COLLAPSED_KEY, '1');
    expect(TestBed.inject(SideNavState).collapsed()).toBe(true);
  });

  it('persists each toggle, so a fresh instance reads it back', () => {
    const state = TestBed.inject(SideNavState);
    state.toggle();
    expect(state.collapsed()).toBe(true);
    expect(localStorage.getItem(SIDE_NAV_COLLAPSED_KEY)).toBe('1');
    state.toggle();
    expect(localStorage.getItem(SIDE_NAV_COLLAPSED_KEY)).toBe('0');
    TestBed.resetTestingModule();
    expect(TestBed.inject(SideNavState).collapsed()).toBe(false);
  });

  it('falls back to expanded, and still toggles in memory, when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied');
    });
    const state = TestBed.inject(SideNavState);
    expect(state.collapsed()).toBe(false);
    state.toggle();
    expect(state.collapsed()).toBe(true);
  });
});
