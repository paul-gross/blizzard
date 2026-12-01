import type { hubApi, HubSettingRow as WireHubSettingRow, HubSettingsChange } from 'fleet/hub-api';

import { hubSettingsWriteRefusal, toHubSettings, toHubSettingsHistoryPage } from './hub-settings.translate';

const ROW: WireHubSettingRow = { key: 'alpha', value: 60, default: 300, lifetime: 'pass', source: 'entry', revision: 3, written_at: null, written_by: null };

describe('toHubSettings', () => {
  it("carries each key's default beside its value", () => {
    expect(toHubSettings({ revision: 7, settings: [ROW] }).settings[0]).toMatchObject({ key: 'alpha', value: 60, default: 300 });
  });

  it('reads a row without a default as naming none', () => {
    expect(toHubSettings({ revision: 7, settings: [{ ...ROW, default: undefined }] }).settings[0].default).toBeUndefined();
  });
});

it('preserves settings and history fields including cursors and field values', () => {
  const settings = { revision: 7, settings: [{ key: 'key', value: { a: 1 }, default: null, lifetime: 'pass' as const, source: 'default' as const, revision: null, written_at: null, written_by: null }] };
  expect(toHubSettings(settings)).toEqual(settings);
  const page = { changes: [{ id: 2, revision: 7, op: 'edit' as const, door: 'api' as const, actor: 'a', recorded_at: 'now', apply_id: null,
    diff: [{ field: 'key', old: null, new: { a: 1 }, old_label: null, new_label: 'new' }] }], next_before: 2 };
  expect(toHubSettingsHistoryPage(page)).toEqual(page);
});

it('translates every known vocabulary and retains unforeseen spellings', () => {
  const row: WireHubSettingRow = { key: 'key', value: 1, default: 1, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null };
  const change: HubSettingsChange = { id: 1, revision: 1, op: 'edit', door: 'api', actor: 'a', recorded_at: 'now', apply_id: null, diff: [] };
  for (const lifetime of ['pass', 'session', 'boot', 'immutable'] satisfies hubApi.Lifetime[]) {
    expect(toHubSettings({ revision: 1, settings: [{ ...row, lifetime }] }).settings[0].lifetime).toBe(lifetime);
  }
  for (const source of ['entry', 'default'] satisfies WireHubSettingRow['source'][]) {
    expect(toHubSettings({ revision: 1, settings: [{ ...row, source }] }).settings[0].source).toBe(source);
  }
  for (const op of ['seed', 'edit', 'create', 'retire', 'enable'] satisfies hubApi.Op[]) {
    expect(toHubSettingsHistoryPage({ changes: [{ ...change, op }], next_before: null }).changes[0].op).toBe(op);
  }
  for (const door of ['seed', 'cli', 'page', 'api', 'apply'] satisfies hubApi.Door[]) {
    expect(toHubSettingsHistoryPage({ changes: [{ ...change, door }], next_before: null }).changes[0].door).toBe(door);
  }
  const settings = toHubSettings({ revision: 1, settings: [{ ...row, lifetime: 'future-lifetime' as hubApi.Lifetime, source: 'future-source' as WireHubSettingRow['source'] }] });
  expect(settings.settings[0]).toMatchObject({ lifetime: { kind: 'unknown', raw: 'future-lifetime' }, source: { kind: 'unknown', raw: 'future-source' } });
  const history = toHubSettingsHistoryPage({ changes: [{ ...change, op: 'future-op' as hubApi.Op, door: 'future-door' as hubApi.Door }], next_before: null });
  expect(history.changes[0]).toMatchObject({ op: { kind: 'unknown', raw: 'future-op' }, door: { kind: 'unknown', raw: 'future-door' } });
});

describe('hubSettingsWriteRefusal', () => {
  it("puts the hub's whole-config settings-invalid body on the page line", () => {
    const message = "produces_mode must be one of ['enforce', 'warn'], got 'bogus'";
    const body = { type: 'urn:blizzard:problem:settings-invalid', status: 422, detail: `config: ${message}`, errors: { config: message } };
    expect(hubSettingsWriteRefusal(body, ['produces_mode'])).toEqual({ ok: false, fields: {}, form: `config: ${message}` });
  });

  it('places a message keyed by a sent key on that key, and keeps the page line for any other', () => {
    expect(hubSettingsWriteRefusal({ status: 422, detail: 'd', errors: { a: 'too small' } }, ['a'])).toEqual({ ok: false, fields: { a: 'too small' }, form: null });
    expect(hubSettingsWriteRefusal({ status: 422, detail: 'd', errors: { a: 'too small', config: 'x' } }, ['a'])).toEqual({ ok: false, fields: { a: 'too small' }, form: 'd' });
  });

  it("words a list-shaped request-validation detail on the page line", () => {
    const body = { detail: [{ loc: ['body', 'set'], msg: 'Input should be a valid dictionary', type: 'dict_type' }] };
    const outcome = hubSettingsWriteRefusal(body, ['a']);
    expect(outcome.ok ? null : outcome.form).toContain('Input should be a valid dictionary');
  });

  it('words a revision conflict, and falls back to Save failed. for a network error', () => {
    const conflict = hubSettingsWriteRefusal({ type: 'urn:blizzard:problem:revision-conflict', status: 409, detail: 'conflict' }, ['a']);
    expect(conflict.ok ? null : conflict.form).toContain('Someone else changed the settings');
    expect(hubSettingsWriteRefusal(new Error('network'), ['a'])).toEqual({ ok: false, fields: {}, form: 'Save failed.' });
  });
});
