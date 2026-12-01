import hubContract from '../../../../../../../contracts/config/hub.json';

import { fallbackSpec, HUB_SETTING_GROUPS, settingSpec, type SettingKind } from './hub-settings-catalog.model';

const specs = HUB_SETTING_GROUPS.flatMap((g) => g.settings);

it('declares each key once, titled and explained, in a titled group', () => {
  expect(new Set(specs.map((s) => s.key)).size).toBe(specs.length);
  for (const group of HUB_SETTING_GROUPS) {
    expect(group.title && group.intro && group.settings.length).toBeTruthy();
  }
  for (const spec of specs) expect(spec.title && spec.prose).toBeTruthy();
});

it('offers every choice and unit list in order', () => {
  for (const { kind } of specs) {
    if (kind.type === 'enum' || kind.type === 'set') expect(kind.choices.length).toBeGreaterThan(1);
    if (kind.type === 'number' && kind.units) {
      const factors = kind.units.map((u) => u.factor);
      expect(factors).toEqual([...factors].sort((a, b) => a - b));
    }
  }
});

it('finds a declared key, and edits an undeclared one as JSON', () => {
  expect(settingSpec('produces_mode')?.kind.type).toBe('enum');
  expect(settingSpec('brand_new')).toBeUndefined();
  expect(fallbackSpec('brand_new')).toEqual({ key: 'brand_new', title: 'brand_new', prose: '', kind: { type: 'json' } });
});

const CONTRACT_TYPE: Record<SettingKind['type'], (kind: SettingKind) => string> = {
  bool: () => 'boolean',
  enum: () => 'string',
  set: () => 'list of strings',
  number: (kind) => (kind.type === 'number' && kind.integer ? 'integer' : 'number'),
  json: () => '',
};

it("describes exactly the hub contract's live keys, each with a control for its type", () => {
  const live = hubContract.keys.filter((k) => k.lifetime === 'pass' && !k.deprecated);
  expect(specs.map((s) => s.key).sort()).toEqual(live.map((k) => k.path).sort());
  for (const key of live) {
    const kind = settingSpec(key.path)!.kind;
    expect(`${key.path}: ${CONTRACT_TYPE[kind.type](kind)}`).toBe(`${key.path}: ${key.type}`);
  }
});
