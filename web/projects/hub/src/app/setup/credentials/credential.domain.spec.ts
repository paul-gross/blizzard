import { describe, expect, it } from 'vitest';

import { credentialChoice } from './credential.builders';
import { createSettingsUnavailable, EMPTY_CREDENTIAL_DRAFT, liveCredentials, removedCreateSettings, withSyncedSettings } from './credential.domain';

describe('liveCredentials', () => {
  it('drops retired credentials', () => {
    expect(liveCredentials([credentialChoice(), credentialChoice({ id: 'cred_old', retired: true })]).map((c) => c.id)).toEqual(['cred_1']);
  });
});

describe('credential create eligibility', () => {
  it('identifies unavailable schemas and entered settings removed from the selected binding', () => {
    const type = { kind: 'unknown' as const, raw: 'text' };
    const bindings = [{ name: 'token', forgeKind: 'github', settings: [{ key: 'kept', type }] }];
    const draft = { ...EMPTY_CREDENTIAL_DRAFT, binding: 'token', settings: [
      { binding: 'token', key: 'kept', type, text: 'value' },
      { binding: 'token', key: 'removed', type, text: 'value' },
      { binding: 'token', key: 'empty', type, text: '  ' },
      { binding: 'other', key: 'other', type, text: 'value' },
    ] };
    expect(createSettingsUnavailable(draft, bindings)).toBe(false);
    expect(removedCreateSettings(draft, bindings)).toEqual(['removed']);
    expect(createSettingsUnavailable(draft, [])).toBe(true);
    expect(removedCreateSettings(draft, [])).toEqual([]);
    expect(createSettingsUnavailable({ ...draft, binding: '' }, [])).toBe(false);
    expect(removedCreateSettings(draft, [{ ...bindings[0], settings: [...bindings[0].settings, { key: 'removed', type }] }])).toEqual([]);
    expect(removedCreateSettings({ ...draft, binding: 'other' }, [{ name: 'other', forgeKind: 'gitlab', settings: [] }])).toEqual(['other']);
  });

  it('re-syncs create-draft settings to the bindings, keeping entered text', () => {
    const str = { kind: 'unknown', raw: 'string' } as const;
    const int = { kind: 'positive-integer' } as const;
    const draft = { ...EMPTY_CREDENTIAL_DRAFT, binding: 'token', settings: [
      { binding: 'token', key: 'host', type: str, text: 'example.com' },
      { binding: 'gone', key: 'old', type: str, text: 'kept' },
    ] };
    const bindings = [{ name: 'token', forgeKind: 'github', settings: [{ key: 'host', type: int }, { key: 'port', type: str }] }];
    expect(withSyncedSettings(draft, bindings).settings).toEqual([
      { binding: 'token', key: 'host', type: int, text: 'example.com' },
      { binding: 'gone', key: 'old', type: str, text: 'kept' },
      { binding: 'token', key: 'port', type: str, text: '' },
    ]);
    expect(withSyncedSettings(draft, bindings).binding).toBe('token');
    expect(withSyncedSettings({ ...draft, settings: [] }, []).settings).toEqual([]);
  });
});
