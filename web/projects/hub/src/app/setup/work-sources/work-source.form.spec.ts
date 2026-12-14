import { Injector, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import { EMPTY_WORK_SOURCE_DRAFT, HELD_FOR_MESSAGE, TIMEOUT_MESSAGE, type WorkSourceDraft } from './work-source.domain';
import { workSourceCreateRules, workSourceEditRules } from './work-source.form';

function invalid(rules: typeof workSourceCreateRules, draft: Partial<WorkSourceDraft>) {
  const f = form(signal<WorkSourceDraft>({ ...EMPTY_WORK_SOURCE_DRAFT, ...draft }), rules, { injector: TestBed.inject(Injector) });
  return (Object.keys(EMPTY_WORK_SOURCE_DRAFT) as (keyof WorkSourceDraft)[]).filter((key) => f[key]().errors().length > 0);
}

const FILLED = { slug: 's', provider: 'github', locator: 'a/b', forge: 'frg_github' };

describe('the work-source rules', () => {
  for (const [name, rules] of [
    ['create', workSourceCreateRules],
    ['edit', workSourceEditRules],
  ] as const) {
    it(`require the slug, provider, locator, and forge on ${name}`, () => {
      expect(invalid(rules, {})).toEqual(['slug', 'provider', 'locator', 'forge']);
      expect(invalid(rules, { ...FILLED, forge: '' })).toEqual(['forge']);
      expect(invalid(rules, { ...FILLED, slug: '  ' })).toEqual(['slug']);
    });

    it(`leave the name, credential, and annotate optional on ${name}`, () => {
      expect(invalid(rules, FILLED)).toEqual([]);
    });

    it(`carry the hold and timeout, judged only off the default, on ${name}`, () => {
      expect(invalid(rules, { ...FILLED, heldForSeconds: 'x', timeoutSeconds: '0' })).toEqual([]);
      const stated = { ...FILLED, heldForDefault: false, timeoutDefault: false };
      expect(invalid(rules, { ...stated, heldForSeconds: '0', timeoutSeconds: '2.5' })).toEqual([]);
      const f = form(signal<WorkSourceDraft>({ ...EMPTY_WORK_SOURCE_DRAFT, ...stated, heldForSeconds: '-1', timeoutSeconds: '0' }), rules, {
        injector: TestBed.inject(Injector),
      });
      expect(f.heldForSeconds().errors().map((e) => e.message)).toEqual([HELD_FOR_MESSAGE]);
      expect(f.timeoutSeconds().errors().map((e) => e.message)).toEqual([TIMEOUT_MESSAGE]);
      expect(form(signal<WorkSourceDraft>({ ...EMPTY_WORK_SOURCE_DRAFT }), rules, { injector: TestBed.inject(Injector) }).heldForSeconds().disabled()).toBe(true);
    });
  }
});
