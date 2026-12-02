import { SETTINGS_SECTIONS, SETUP_SECTIONS, visibleSettingsSections } from './sections.model';

describe('SETUP_SECTIONS', () => {
  it('lists the eight Setup sections in order, each routed by its key', () => {
    expect(SETUP_SECTIONS.map((section) => section.key)).toEqual([
      'projects',
      'work-sources',
      'repositories',
      'forges',
      'credentials',
      'secrets',
      'urgencies',
      'changes',
    ]);
    for (const section of SETUP_SECTIONS) expect(section.path).toBe(`/setup/${section.key}`);
  });
});

describe('SETTINGS_SECTIONS', () => {
  it('lists Account, Hub settings and Members, with Hub settings at /settings/hub', () => {
    expect(SETTINGS_SECTIONS.map(({ key, path }) => [key, path])).toEqual([
      ['account', '/settings/account'],
      ['hub-settings', '/settings/hub'],
      ['members', '/settings/members'],
    ]);
  });
});

describe('visibleSettingsSections', () => {
  const keys = (access: Parameters<typeof visibleSettingsSections>[0]) => visibleSettingsSections(access).map((s) => s.key);

  it('always shows Account', () => {
    expect(keys({ setup: false, hubSettings: false, members: false })).toEqual(['account']);
  });

  it('adds each gated section only with its own access', () => {
    expect(keys({ setup: true, hubSettings: true, members: false })).toEqual(['account', 'hub-settings']);
    expect(keys({ setup: true, hubSettings: false, members: true })).toEqual(['account', 'members']);
    expect(keys({ setup: true, hubSettings: true, members: true })).toEqual(['account', 'hub-settings', 'members']);
  });
});
