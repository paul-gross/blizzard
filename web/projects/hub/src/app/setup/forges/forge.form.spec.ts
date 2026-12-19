import { Injector, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import { EMPTY_FORGE_DRAFT, type ForgeDraft } from './forge.domain';
import { forgeCreateRules, forgeEditRules } from './forge.form';

const FILLED: ForgeDraft = {
  ...EMPTY_FORGE_DRAFT,
  slug: 'ghe',
  name: 'Enterprise',
  kind: 'github',
  apiBase: 'https://ghe.test',
};

const stated = (watching: string | null, sweeping: string | null): ForgeDraft => ({
  ...FILLED,
  watchingReserveDefault: watching === null,
  watchingReservePct: watching ?? '',
  sweepingReserveDefault: sweeping === null,
  sweepingReservePct: sweeping ?? '',
});

function judge(rules: typeof forgeCreateRules, draft: Partial<ForgeDraft>) {
  const f = form(signal<ForgeDraft>({ ...EMPTY_FORGE_DRAFT, ...draft }), rules, { injector: TestBed.inject(Injector) });
  const invalid = (field: keyof ForgeDraft) => f[field]().errors().length > 0;
  const marked = (field: keyof ForgeDraft) => f[field]().required();
  return { f, invalid, marked };
}

describe('the forge rules', () => {
  it('mark slug, kind, and API base required on create, and not name or web base', () => {
    const { marked } = judge(forgeCreateRules, {});
    expect(['slug', 'name', 'kind', 'apiBase', 'webBase'].map((k) => marked(k as keyof ForgeDraft))).toEqual([
      true, false, true, true, false,
    ]);
  });

  it('mark slug, name, and API base required on edit, and do not judge the kind', () => {
    const { marked, invalid } = judge(forgeEditRules, { ...FILLED, kind: '' });
    expect(['slug', 'name', 'kind', 'apiBase', 'webBase'].map((k) => marked(k as keyof ForgeDraft))).toEqual([
      true, true, false, true, false,
    ]);
    expect(invalid('kind')).toBe(false);
  });

  it('refuse a blank or whitespace required field and accept a filled draft', () => {
    expect(judge(forgeCreateRules, {}).f().valid()).toBe(false);
    expect(judge(forgeCreateRules, { ...FILLED, kind: '  ' }).invalid('kind')).toBe(true);
    expect(judge(forgeCreateRules, FILLED).f().valid()).toBe(true);
    expect(judge(forgeEditRules, { ...FILLED, name: '' }).invalid('name')).toBe(true);
    expect(judge(forgeEditRules, FILLED).f().valid()).toBe(true);
  });

  it('judge a reserve only while its default is not chosen, as a whole percentage', () => {
    expect(judge(forgeCreateRules, FILLED).f.watchingReservePct().disabled()).toBe(true);
    expect(judge(forgeCreateRules, FILLED).f.sweepingReservePct().disabled()).toBe(true);
    expect(judge(forgeCreateRules, stated('0', '100')).f().valid()).toBe(true);
    for (const text of ['', '101', '-1', '2.5', 'x']) {
      expect(judge(forgeCreateRules, stated(text, null)).invalid('watchingReservePct')).toBe(true);
      expect(judge(forgeEditRules, stated(null, text)).invalid('sweepingReservePct')).toBe(true);
    }
  });

  it('refuse a sweeping reserve below the watching one, a default side judged at its default', () => {
    expect(judge(forgeEditRules, stated('30', '20')).invalid('sweepingReservePct')).toBe(true);
    expect(judge(forgeEditRules, stated(null, '19')).invalid('sweepingReservePct')).toBe(true);
    expect(judge(forgeEditRules, stated('50', null)).invalid('watchingReservePct')).toBe(true);
    for (const draft of [stated('40', null), stated(null, '20'), stated('30', '60'), stated(null, null)]) {
      expect(judge(forgeEditRules, draft).f().valid()).toBe(true);
    }
  });

  it('accept a blank, positive timeout and refuse zero, a negative, or text', () => {
    for (const ok of ['', ' ', '0.5', '30', '.5', '1e1']) expect(judge(forgeEditRules, { ...FILLED, attemptTimeout: ok }).invalid('attemptTimeout')).toBe(false);
    for (const bad of ['0', '-1', 'soon', 'Infinity', '1e400', '0x10', '1_000']) expect(judge(forgeCreateRules, { ...FILLED, attemptTimeout: bad }).invalid('attemptTimeout')).toBe(true);
  });

  it('accept blank, none, or up to five delays of 0 or more, and refuse anything else', () => {
    for (const ok of ['', 'none', 'NONE', '0', '1, 3', '1,2,3,4,5']) expect(judge(forgeEditRules, { ...FILLED, retryDelays: ok }).invalid('retryDelays')).toBe(false);
    for (const bad of ['-1', '1,,3', '1, x', '1,2,3,4,5,6', 'Infinity', '0x10', '1_000']) expect(judge(forgeCreateRules, { ...FILLED, retryDelays: bad }).invalid('retryDelays')).toBe(true);
  });
});
