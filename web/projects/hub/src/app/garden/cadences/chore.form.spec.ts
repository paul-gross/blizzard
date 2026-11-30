import { Injector, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import { type ChoreDraft, EMPTY_CHORE_DRAFT } from '../core/cadence.domain';
import { choreEditRules } from './chore.form';

function kinds(draft: Partial<ChoreDraft>) {
  const f = form(signal<ChoreDraft>({ ...EMPTY_CHORE_DRAFT, key: 'nightly', routine: 'nightly', ...draft }), choreEditRules, {
    injector: TestBed.inject(Injector),
  });
  const of = (field: keyof ChoreDraft) => f[field]().errors().map((e) => e.kind);
  return { key: of('key'), routine: of('routine'), scopes: of('scopes'), valid: f().valid() };
}

describe('the chore rules', () => {
  it('require a routine', () => {
    expect(kinds({ routine: '' }).routine).toEqual(['required']);
    expect(kinds({}).valid).toBe(true);
  });

  it('leave the fixed key unjudged', () => {
    expect(kinds({ key: '' })).toMatchObject({ key: [], valid: true });
  });

  it('require at least one scope only when the scopes are chosen', () => {
    expect(kinds({ scopesMode: 'chosen', scopes: [] })).toMatchObject({ scopes: ['scopes'], valid: false });
    expect(kinds({ scopesMode: 'chosen', scopes: ['web'] }).valid).toBe(true);
    expect(kinds({ scopesMode: 'default', scopes: [] }).valid).toBe(true);
    expect(kinds({ scopesMode: 'all', scopes: [] }).valid).toBe(true);
  });
});
