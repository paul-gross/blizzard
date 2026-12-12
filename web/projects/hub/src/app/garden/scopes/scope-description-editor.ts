import { type Injector, signal } from '@angular/core';
import { apply, form } from '@angular/forms/signals';
import { createRefusalState } from 'fleet/forms';

import { EMPTY_SCOPE_DESCRIPTION_DRAFT, type ScopeDescriptionBaseline, type ScopeDescriptionDraft } from '../core/scope.domain';
import { SCOPE_DESCRIPTION_RULES } from './scope.form';

/** One scope description editor: the baseline it opened on, its working draft, the field tree over it, and the refusal
 * that tree shows. */
export function createScopeDescriptionEditor(injector: Injector) {
  const baseline = signal<ScopeDescriptionBaseline | null>(null);
  const draft = signal<ScopeDescriptionDraft>(EMPTY_SCOPE_DESCRIPTION_DRAFT);
  const refusal = createRefusalState<ScopeDescriptionDraft>();
  const tree = form(
    draft,
    (p) => {
      apply(p, SCOPE_DESCRIPTION_RULES);
      apply(p, refusal.schema);
    },
    { injector },
  );
  return { baseline, draft, refusal, form: tree };
}

export type ScopeDescriptionEditor = ReturnType<typeof createScopeDescriptionEditor>;
