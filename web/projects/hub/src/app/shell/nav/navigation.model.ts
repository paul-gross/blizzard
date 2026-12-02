import type { NavAccess } from '../../core/auth/nav-access.model';
import { SETTINGS_SECTIONS, SETUP_SECTIONS, type Section, type SettingsSection, visibleSettingsSections } from '../../core/sections.model';

/** Route tabs shared by the settled shell and its noninteractive loading chrome. */
export const DESKTOP_TABS = [
  { key: 'board', label: 'Board', route: '/board' },
  { key: 'delivery', label: 'Delivery', route: '/delivery' },
  { key: 'fleet', label: 'Fleet', route: '/fleet' },
  { key: 'graphs', label: 'Graphs', route: '/graphs' },
  { key: 'gardening', label: 'Gardening', route: '/gardening' },
  { key: 'events', label: 'Events', route: '/events' },
] as const;

export const MOBILE_TABS = DESKTOP_TABS.filter((tab) => tab.key !== 'graphs');

export const MOBILE_TAB_ITEMS = MOBILE_TABS.map((tab) => ({
  testid: `tab-${tab.key}`,
  label: tab.label,
  route: tab.route,
}));

/** One route nested under a sidebar entry, with the access flag that gates it, if any. */
export interface SideNavSub {
  readonly key: string;
  readonly label: string;
  readonly route: string;
  readonly access?: SettingsSection['access'];
}

/** One sidebar entry: a top-level route, its icon path (16x16 stroke), and any sub-routes nested under it when active. */
export interface SideNavEntry {
  readonly key: string;
  readonly label: string;
  readonly route: string;
  readonly icon: string;
  readonly subs?: readonly SideNavSub[];
  /** Active only on its sub-routes, not on everything under `route` — for entries sharing a parent path. */
  readonly matchSubs?: boolean;
  /** Its subs exist only under a project lens: on All the entry opens a doorway and lists none. */
  readonly lensedSubs?: boolean;
}

const tab = (key: (typeof DESKTOP_TABS)[number]['key']) => DESKTOP_TABS.find((item) => item.key === key)!;

const ICONS: Readonly<Record<string, string>> = {
  board: 'M4 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM5.5 5v6M8 5v3M10.5 5v5',
  delivery: 'M6.1 3.5a1.6 1.6 0 1 1-3.2 0a1.6 1.6 0 1 1 3.2 0M6.1 12.5a1.6 1.6 0 1 1-3.2 0a1.6 1.6 0 1 1 3.2 0M4.5 5.1v5.8M13.1 12.5a1.6 1.6 0 1 1-3.2 0a1.6 1.6 0 1 1 3.2 0M11.5 10.9V6a2.5 2.5 0 0 0-2.5-2.5H8M9.5 2L8 3.5 9.5 5',
  fleet: 'M2.5 3h11v4h-11zM2.5 9h11v4h-11zM5 5h.01M5 11h.01',
  graphs: 'M1.7 11.5a1.8 1.8 0 1 0 3.6 0 1.8 1.8 0 1 0-3.6 0zM6.2 4.5a1.8 1.8 0 1 0 3.6 0 1.8 1.8 0 1 0-3.6 0zM10.7 11.5a1.8 1.8 0 1 0 3.6 0 1.8 1.8 0 1 0-3.6 0zM4.47 9.99L7.03 6.01M8.97 6.01l2.56 3.98',
  gardening: 'M8 14V7M8 9c-3 0-4.5-2-4.5-5 3 0 4.5 2 4.5 5zM8 7.5c0-2.5 1.5-4 4.5-4 0 2.5-1.5 4-4.5 4z',
  events: 'M3 3a1 1 0 1 0 0 2 1 1 0 1 0 0-2zM3 7a1 1 0 1 0 0 2 1 1 0 1 0 0-2zM3 11a1 1 0 1 0 0 2 1 1 0 1 0 0-2zM6 4h8M6 8h6M6 12h7',
  setup: 'M2.5 3h8M2.5 8h5M2.5 13h8M12.5 1.5v3M9.5 6.5v3M12.5 11.5v3M12.5 3h1M9.5 8h4M12.5 13h1',
  settings: 'M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4',
};

const entry = (
  key: (typeof DESKTOP_TABS)[number]['key'],
  subs?: SideNavEntry['subs'],
  lensedSubs?: boolean,
): SideNavEntry => ({
  ...tab(key),
  icon: ICONS[key],
  subs,
  lensedSubs,
});

const GARDEN_SUBS = ['scopes', 'routines', 'cadences', 'runs', 'findings', 'proposals'].map((key) => ({
  key,
  label: key[0].toUpperCase() + key.slice(1),
  route: `/gardening/${key}`,
}));

/** The desktop sidebar's route entries, in one flat list; Setup follows them for callers {@link NavAccess} lets in. */
export const SIDEBAR_ENTRIES: readonly SideNavEntry[] = [
  entry('board'),
  entry('delivery'),
  entry('fleet'),
  entry('graphs'),
  entry('gardening', GARDEN_SUBS, true),
  entry('events'),
];

const subsOf = (sections: readonly (Section | SettingsSection)[]): readonly SideNavSub[] =>
  sections.map(({ key, label, path, ...rest }) => ({ key, label, route: path, access: 'access' in rest ? rest.access : undefined }));

/** Project setup: the `/setup` sections that configure what the fleet works on. */
export const SETUP_ENTRY: SideNavEntry = {
  key: 'setup',
  label: 'Setup',
  route: SETUP_SECTIONS[0].path,
  icon: ICONS['setup'],
  matchSubs: true,
  subs: subsOf(SETUP_SECTIONS),
};

/** The bottom-pinned settings entry: the user's own account, then the sections {@link NavAccess} opens. */
export const SETTINGS_ENTRY: SideNavEntry = {
  key: 'settings',
  label: 'Settings',
  route: SETTINGS_SECTIONS[0].path,
  icon: ICONS['settings'],
  matchSubs: true,
  subs: subsOf(SETTINGS_SECTIONS),
};

/** The Settings entry with the subs `access` does not open dropped. */
export function settingsEntryFor(access: NavAccess): SideNavEntry {
  return { ...SETTINGS_ENTRY, subs: subsOf(visibleSettingsSections(access)) };
}
