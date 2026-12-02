import { describe, expect, it } from 'vitest';
import { SETTINGS_SECTIONS, SETUP_SECTIONS } from '../../core/sections.model';
import {
  DESKTOP_TABS,
  MOBILE_TABS,
  MOBILE_TAB_ITEMS,
  SETTINGS_ENTRY,
  SETUP_ENTRY,
  SIDEBAR_ENTRIES,
  settingsEntryFor,
} from './navigation.model';

describe('shell route tabs', () => {
  it('keeps Graphs desktop-only without changing mobile order', () => {
    expect(DESKTOP_TABS.map((tab) => tab.label)).toEqual(['Board', 'Delivery', 'Fleet', 'Graphs', 'Gardening', 'Events']);
    expect(MOBILE_TABS.map((tab) => tab.label)).toEqual(['Board', 'Delivery', 'Fleet', 'Gardening', 'Events']);
    expect(MOBILE_TAB_ITEMS).toEqual(MOBILE_TABS.map((tab) => ({
      testid: `tab-${tab.key}`, label: tab.label, route: tab.route,
    })));
  });
});

describe('sidebar entries', () => {
  it('lists the route entries in order, Setup and Settings subs from the section catalogs', () => {
    expect(SIDEBAR_ENTRIES.map((entry) => entry.key)).toEqual(['board', 'delivery', 'fleet', 'graphs', 'gardening', 'events']);
    expect(SETUP_ENTRY.subs?.map((sub) => [sub.key, sub.label, sub.route])).toEqual(
      SETUP_SECTIONS.map((section) => [section.key, section.label, section.path]),
    );
    expect(SETTINGS_ENTRY.subs?.map((sub) => [sub.key, sub.route, sub.access])).toEqual(
      SETTINGS_SECTIONS.map((section) => [section.key, section.path, section.access]),
    );
    expect(SETUP_ENTRY.route).toBe('/setup/projects');
    expect(SETTINGS_ENTRY.route).toBe('/settings/account');
  });

  it.each([
    [{ setup: false, hubSettings: false, members: false }, ['account']],
    [{ setup: true, hubSettings: true, members: false }, ['account', 'hub-settings']],
    [{ setup: true, hubSettings: false, members: true }, ['account', 'members']],
    [{ setup: true, hubSettings: true, members: true }, ['account', 'hub-settings', 'members']],
  ])('keeps the Settings subs %o opens', (access, keys) => {
    expect(settingsEntryFor(access).subs?.map((sub) => sub.key)).toEqual(keys);
  });
});
