import { settingSpec, fallbackSpec, type SettingSpec } from './hub-settings-catalog.model';
import type { HubSettingRow } from './hub-settings.domain';
import {
  defaultText, draftOf, editBaseOf, withDraft, groupsOf, hasUnsaved, parseDraft, saveOf, statusOf, textOf, unitFor, withoutError, writeOf,
  type SettingDraft, type SettingFieldVm,
} from './hub-settings-draft.model';

const spec = (key: string): SettingSpec => settingSpec(key)!;
const row = (key: string, value: unknown, extra: Partial<HubSettingRow> = {}): HubSettingRow => ({
  key, value, default: value, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null, ...extra,
});
const fieldOf = (r: HubSettingRow, draft?: SettingDraft): SettingFieldVm =>
  groupsOf([r], draft ? { [r.key]: draft } : {}).flatMap((g) => g.fields)[0];

describe('units and text', () => {
  it('picks the largest unit that holds the value whole', () => {
    const units = [{ label: 's', factor: 1 }, { label: 'min', factor: 60 }, { label: 'h', factor: 3600 }];
    expect(unitFor(units, 7200)).toBe(3600);
    expect(unitFor(units, 90)).toBe(1);
    expect(unitFor(units, 0)).toBe(1);
    expect(unitFor(undefined, 7200)).toBe(1);
  });

  it('reads a value as control text for its kind', () => {
    expect(textOf(spec('action_pass_seconds'), 300, 60)).toBe('5');
    expect(textOf(spec('egress.datasets'), ['a', 'b'], 1)).toBe('a,b');
    expect(textOf(spec('produces_mode'), 'warn', 1)).toBe('warn');
    expect(draftOf(spec('action_pass_seconds'), 300)).toEqual({ text: '5', unit: 60, reset: false, exact: 300 });
  });
});

describe('parseDraft', () => {
  it('names the command, and its hub, that sets a value too large for the board', () => {
    const target = { hubUrl: 'https://hub.example.invalid', tenantId: 'ten_a' };
    expect(parseDraft(spec('action_pass_seconds'), draft('9007199254740993'), 60, target)).toEqual({
      error: expect.stringContaining('winter hub admin settings set action_pass_seconds <value> --hub-url https://hub.example.invalid'),
    });
    expect(parseDraft(spec('action_pass_seconds'), draft('9007199254740993'), 60)).toEqual({ error: expect.stringContaining('public_url') });
  });

  const draft = (text: string, unit = 1): SettingDraft => ({ text, unit, reset: false });

  it('scales decimal minutes exactly before checking the whole seconds sent on save', () => {
    const key = 'sweeps.cadence.interval_seconds';
    const saved = row(key, 60);
    for (const text of ['150119987579000.2', '1.501199875790002e14']) {
      const field = fieldOf(saved, draft(text, 60));
      expect(writeOf([field])).toEqual({ set: { [key]: 9007199254740012 }, unset: [] });
    }
    expect(writeOf([fieldOf(saved, draft('150119987579000.201', 60))])).toBeNull();
    expect(writeOf([fieldOf(saved, draft('1e-999999999', 60))])).toBeNull();
  });

  it('refuses rounded sweep intervals, including overflow after converting units', () => {
    const key = 'sweeps.close_drain.interval_seconds';
    const saved = row(key, 60);
    for (const edit of [draft('9007199254740993'), draft('150119987579017', 60), draft('1e400')]) {
      const field = fieldOf(saved, edit);
      expect(field.parsed).toEqual({ error: expect.stringContaining(`winter hub admin settings set ${key}`) });
      expect(writeOf([field])).toBeNull();
    }
    expect(parseDraft(spec(key), draft('9007199254740991'), 60)).toEqual({ value: Number.MAX_SAFE_INTEGER });
  });

  it('does not present an unsafe stored interval as an exact value or write it back', () => {
    const key = 'sweeps.cadence.interval_seconds';
    for (const value of [2 ** 53, Infinity]) {
      const field = fieldOf(row(key, value, { default: 60, source: 'entry' }));
      expect(field.draft.text).toBe('');
      expect(field.parsed).toEqual({ error: expect.stringContaining('Too large') });
      expect(writeOf([field])).toEqual({ set: {}, unset: [] });
    }
  });

  it('reads each kind', () => {
    expect(parseDraft(spec('close_forge_writes_enabled'), draft('true'), false)).toEqual({ value: true });
    expect(parseDraft(spec('produces_mode'), draft('enforce'), 'warn')).toEqual({ value: 'enforce' });
    expect(parseDraft(spec('produces_mode'), draft('bogus'), 'warn')).toEqual({ error: 'Choose one of the options.' });
    expect(parseDraft(spec('action_pass_seconds'), draft('5', 60), 300)).toEqual({ value: 300 });
    expect(parseDraft(fallbackSpec('x'), draft('{"a":1}'), {})).toEqual({ value: { a: 1 } });
    expect(parseDraft(fallbackSpec('x'), draft('plain'), 'old')).toEqual({ value: 'plain' });
  });

  it('refuses what the hub would refuse', () => {
    expect(parseDraft(spec('action_pass_seconds'), draft(''), 300)).toEqual({ error: 'Enter a number.' });
    expect(parseDraft(spec('action_pass_seconds'), draft('1.5'), 300)).toEqual({ error: 'Must be a whole number of seconds.' });
    expect(parseDraft(spec('action_pass_seconds'), draft('0'), 300)).toEqual({ error: 'Must be at least 1 seconds.' });
    expect(parseDraft(spec('egress.settle_seconds'), draft('-1'), 0)).toEqual({ error: 'Must be 0 or more.' });
    expect(parseDraft(spec('auth.login_throttle.refill_seconds'), draft('0'), 6)).toEqual({ error: 'Must be more than 0.' });
    expect(parseDraft(spec('egress.datasets'), draft(''), [])).toEqual({ error: 'Choose at least one.' });
    expect(parseDraft(fallbackSpec('x'), draft('{'), {})).toEqual({ error: 'Enter a valid JSON value.' });
  });
});

describe('fields and their status', () => {
  it('shows the default when the hub holds no entry', () => {
    const f = fieldOf(row('produces_mode', 'warn'));
    expect(f).toMatchObject({ dirty: false, overridden: false, matchesDefault: true, defaultText: 'Warn' });
    expect(statusOf(f)).toEqual({ tone: 'default', text: 'Default' });
  });

  it('shows a custom value, and one that equals the default', () => {
    const custom = fieldOf(row('produces_mode', 'enforce', { default: 'warn', source: 'entry' }));
    expect(custom.matchesDefault).toBe(false);
    expect(statusOf(custom)).toEqual({ tone: 'custom', text: 'Custom' });
    const same = fieldOf(row('produces_mode', 'warn', { source: 'entry' }));
    expect(same.matchesDefault).toBe(true);
    expect(statusOf(same)).toEqual({ tone: 'custom', text: 'Custom · same as default' });
  });

  it('marks an edit unsaved, and a reset of a custom value unsaved back to default', () => {
    const edited = fieldOf(row('produces_mode', 'warn'), { text: 'enforce', unit: 1, reset: false });
    expect(edited.dirty).toBe(true);
    expect(statusOf(edited)).toEqual({ tone: 'unsaved', text: 'Unsaved' });
    const reset = fieldOf(row('produces_mode', 'enforce', { default: 'warn', source: 'entry' }), { text: 'warn', unit: 1, reset: true });
    expect(reset.dirty).toBe(true);
    expect(statusOf(reset)).toEqual({ tone: 'unsaved', text: 'Unsaved · back to default' });
  });

  it('takes no default from a hub that names none', () => {
    const f = fieldOf(row('produces_mode', 'warn', { default: undefined, source: 'entry' }));
    expect(f).toMatchObject({ matchesDefault: false, defaultText: null });
  });

  it('words a default in its kind', () => {
    expect(defaultText(spec('close_forge_writes_enabled'), true)).toBe('on');
    expect(defaultText(spec('action_pass_seconds'), 300)).toBe('5 minutes');
    expect(defaultText(spec('egress.batch_limit'), 5000)).toBe('5000 rows');
    expect(defaultText(spec('produces_mode'), undefined)).toBeNull();
  });

  it('words when a custom value was written, and nothing when the hub names no time', () => {
    expect(fieldOf(row('produces_mode', 'warn', { source: 'entry', written_at: '2026-01-02T03:04:05Z' })).writtenAt).not.toMatch(/T03:04:05Z/);
    expect(fieldOf(row('produces_mode', 'warn', { source: 'entry', written_at: '2026-01-02T03:04:05Z' })).writtenAt).not.toBe('');
    expect(fieldOf(row('produces_mode', 'warn')).writtenAt).toBe('');
  });

  it('hints the raw value of a number typed in a larger unit', () => {
    expect(fieldOf(row('action_pass_seconds', 300)).rawHint).toBe(`= ${(300).toLocaleString()} seconds`);
  });
});

describe('values the page does not know or touch', () => {
  it('never reads an untouched key as unsaved, even when its value does not parse', () => {
    const f = fieldOf(row('produces_mode', 'audit'));
    expect(f.dirty).toBe(false);
    expect(statusOf(f).tone).toBe('default');
    expect(saveOf(7, groupsOf([row('produces_mode', 'audit')], {}))).toBeNull();
  });

  it('shows an unknown choice as itself and keeps it', () => {
    const one = fieldOf(row('produces_mode', 'audit'));
    expect(one.spec.kind).toMatchObject({ choices: expect.arrayContaining([expect.objectContaining({ value: 'audit', label: 'audit' })]) });
    expect(one.parsed).toEqual({ value: 'audit' });
    const set = fieldOf(row('egress.datasets', ['steps', 'future']));
    expect(set.dirty).toBe(false);
    expect(set.parsed).toEqual({ value: expect.arrayContaining(['steps', 'future']) });
  });

  it('keeps a large byte value exact', () => {
    const big = 1234567890123457;
    expect(textOf(settingSpec('transcripts.record_max_bytes')!, big, 1024)).not.toBe('');
    expect(draftOf(settingSpec('transcripts.record_max_bytes')!, 1024 ** 4 * 3))
      .toEqual({ text: '3072', unit: 1024 ** 3, reset: false, exact: 1024 ** 4 * 3 });
    const f = fieldOf(row('transcripts.record_max_bytes', big), { text: String(big), unit: 1, reset: false });
    expect(f.parsed).toEqual({ value: big });
    expect(f.dirty).toBe(false);
  });

  it('measures drafts against a captured read until it is released', () => {
    expect(editBaseOf({ revision: 7 }, { revision: 9 })).toEqual({ revision: 7 });
    expect(editBaseOf(null, { revision: 9 })).toEqual({ revision: 9 });
  });
});

describe('groupsOf', () => {
  it('lays keys out in their catalog group, unknown keys under Other, and drops empty groups', () => {
    const groups = groupsOf([row('produces_mode', 'warn'), row('brand_new', 1)], {});
    expect(groups.map((g) => g.id)).toEqual(['work-checks', 'other']);
    expect(groups[1].fields[0].spec.kind).toEqual({ type: 'json' });
  });
});

describe('saving', () => {
  const groups = (drafts: Record<string, SettingDraft>) =>
    groupsOf([row('produces_mode', 'warn'), row('route_token_mode', 'enforce', { default: 'warn', source: 'entry' }), row('action_pass_seconds', 300)], drafts);

  it('has nothing to send without a change', () => {
    expect(hasUnsaved(groups({}))).toBe(false);
    expect(saveOf(7, groups({}))).toBeNull();
    expect(writeOf(groups({}).flatMap((g) => g.fields))).toEqual({ set: {}, unset: [] });
  });

  it('sets edited keys and unsets reset ones at the read revision', () => {
    const g = groups({ produces_mode: { text: 'enforce', unit: 1, reset: false }, route_token_mode: { text: 'warn', unit: 1, reset: true } });
    expect(hasUnsaved(g)).toBe(true);
    expect(saveOf(7, g)).toEqual({ revision: 7, set: { produces_mode: 'enforce' }, unset: ['route_token_mode'] });
  });

  it('sends nothing while a changed key does not parse, or before the settings are read', () => {
    const bad = groups({ action_pass_seconds: { text: 'x', unit: 1, reset: false } });
    expect(saveOf(7, bad)).toBeNull();
    expect(saveOf(undefined, groups({ produces_mode: { text: 'enforce', unit: 1, reset: false } }))).toBeNull();
  });

  it('drops one key from the per-key errors', () => {
    expect(withoutError({ a: 'x', b: 'y' }, 'a')).toEqual({ b: 'y' });
  });
});

describe('a unit switch', () => {
  const bytes = spec('transcripts.record_max_bytes');
  const switched = (value: number, unit: number): SettingDraft => ({ text: textOf(bytes, value, unit), unit, reset: false, exact: value });

  it('carries the exact value across GiB and MiB and back', () => {
    for (const value of [1e12, 2e12, 2 ** 40 + 7, 10000000000001]) {
      for (const unit of [1024 ** 3, 1024 ** 2, 1024]) {
        expect(parseDraft(bytes, switched(value, unit), value)).toEqual({ value });
        const back = draftOf(bytes, value, unit);
        expect(parseDraft(bytes, back, value)).toEqual({ value });
      }
    }
  });

  it('reads typed text as typed: a fraction of a byte is refused, a typed decimal minute is whole', () => {
    expect(parseDraft(bytes, { text: '1.3', unit: 1024 ** 3, reset: false }, 0)).toEqual({ error: 'Must be a whole number of bytes.' });
    expect(parseDraft(spec('action_pass_seconds'), { text: '0.000000001', unit: 1, reset: false }, 300)).toEqual({ error: 'Must be a whole number of seconds.' });
    expect(parseDraft(spec('action_pass_seconds'), { text: '1.1', unit: 60, reset: false }, 300)).toEqual({ value: 66 });
  });

  it('on an untouched key leaves no draft and releases the read, keeping the unit', () => {
    const base = { revision: 7, settings: [row('transcripts.record_max_bytes', 1e12)] };
    expect(withDraft({ base, drafts: {}, units: {} }, 'transcripts.record_max_bytes', switched(1e12, 1024 ** 3)))
      .toEqual({ captured: null, drafts: {}, units: { 'transcripts.record_max_bytes': 1024 ** 3 } });
  });
});

describe('withDraft', () => {
  const base = { revision: 7, settings: [row('action_pass_seconds', 300)] };
  const state = { base, drafts: {}, units: {} };

  it('holds the read while a draft changes something', () => {
    const next = withDraft(state, 'action_pass_seconds', { text: '10', unit: 60, reset: false });
    expect(next).toEqual({ captured: base, drafts: { action_pass_seconds: { text: '10', unit: 60, reset: false } }, units: { action_pass_seconds: 60 } });
  });

  it('drops a reverted draft and releases the read, keeping the unit it was shown in', () => {
    const edited = withDraft(state, 'action_pass_seconds', { text: '10', unit: 60, reset: false });
    const reverted = withDraft({ base, drafts: edited.drafts, units: edited.units }, 'action_pass_seconds', { text: '300', unit: 1, reset: false });
    expect(reverted).toEqual({ captured: null, drafts: {}, units: { action_pass_seconds: 1 } });
  });
});
