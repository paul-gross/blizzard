import { Injector, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import type { RoutineEditDraft } from '../core/routine.domain';
import { routineEditSchema } from './routine.form';

describe('the routine edit rules', () => {
  const tree = (draft: RoutineEditDraft, rules = routineEditSchema(() => true)) =>
    form(signal(draft), rules, { injector: TestBed.inject(Injector) });
  const kindsOf = (draft: RoutineEditDraft) => {
    const f = tree(draft);
    return { graph: f.graph().errors().map((e) => e.kind), urgency: f.urgency().errors().map((e) => e.kind) };
  };

  it('require a graph, and take any urgency, the tenant default included', () => {
    expect(kindsOf({ graph: '', urgency: '' })).toEqual({ graph: ['required'], urgency: [] });
    expect(kindsOf({ graph: 'garden', urgency: '' })).toEqual({ graph: [], urgency: [] });
  });

  it('hold the urgency disabled until its options have loaded', () => {
    const ready = signal(false);
    const f = tree({ graph: 'garden', urgency: '' }, routineEditSchema(() => ready()));
    expect(f.urgency().disabled()).toBe(true);
    expect(f.graph().disabled()).toBe(false);
    ready.set(true);
    expect(f.urgency().disabled()).toBe(false);
  });
});
