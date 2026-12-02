import type { NavAccess } from './auth/nav-access.model';

/** One section of a grouped surface: its key (the URL slug, except `hub-settings`), its label, and its route. */
export interface Section<K extends string = string> {
  readonly key: K;
  readonly label: string;
  readonly path: string;
}

/** A Settings section, tagged with the {@link NavAccess} flag that gates it; untagged sections are open to everyone. */
export interface SettingsSection extends Section<SettingsSectionKey> {
  readonly access?: keyof Pick<NavAccess, 'hubSettings' | 'members'>;
}

/** The Setup group's sections, in display order — the sidebar's Setup subs and the Setup tab row both render these. */
export const SETUP_SECTIONS = [
  { key: 'projects', label: 'Projects', path: '/setup/projects' },
  { key: 'work-sources', label: 'Work sources', path: '/setup/work-sources' },
  { key: 'repositories', label: 'Repositories', path: '/setup/repositories' },
  { key: 'forges', label: 'Forges', path: '/setup/forges' },
  { key: 'credentials', label: 'Credentials', path: '/setup/credentials' },
  { key: 'secrets', label: 'Secrets', path: '/setup/secrets' },
  { key: 'urgencies', label: 'Urgencies', path: '/setup/urgencies' },
  { key: 'changes', label: 'Changes', path: '/setup/changes' },
] as const satisfies readonly Section[];

/** A Setup section's key. */
export type SetupSectionKey = (typeof SETUP_SECTIONS)[number]['key'];

/** A Settings section's key. */
export type SettingsSectionKey = 'account' | 'hub-settings' | 'members';

/** The Settings group's sections, in display order — the sidebar's Settings subs and the Settings tab row both render
 * these. */
export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { key: 'account', label: 'Account', path: '/settings/account' },
  { key: 'hub-settings', label: 'Hub settings', path: '/settings/hub', access: 'hubSettings' },
  { key: 'members', label: 'Members', path: '/settings/members', access: 'members' },
];

/** The Settings sections `access` lets the caller reach. */
export function visibleSettingsSections(access: NavAccess): readonly SettingsSection[] {
  return SETTINGS_SECTIONS.filter((section) => section.access === undefined || access[section.access]);
}
