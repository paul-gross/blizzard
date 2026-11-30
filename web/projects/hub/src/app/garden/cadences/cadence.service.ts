import { computed, type Signal } from '@angular/core';
import { readRefusal } from 'fleet/core';
import { type EditBaseline, type SaveOutcome } from 'fleet/forms';

import type { CadenceDraft } from '../core/cadence.domain';
import { CADENCE_REFUSALS, toEditRequest } from '../core/cadence.translate';
import { injectEditCadenceMutation } from './cadence-edit.mutations';

/** Saves a cadence draft: domain in, a `SaveOutcome` out. */
export interface CadenceService {
  /** Whether an edit is in flight. */
  readonly pending: Signal<boolean>;
  /** Saves `after` against the baseline the edit started from; its revision goes as `If-Match`. */
  edit(before: EditBaseline<CadenceDraft>, after: CadenceDraft): Promise<SaveOutcome<CadenceDraft>>;
}

/**
 * The cadence service over the existing edit mutation. A save resolves only once the mutation's
 * invalidations settle (`bzh:frontend-mutation-settles-on-refresh`). A refusal is answered, never thrown: a field
 * refusal on its field, and anything else — a revision conflict included — on the form line. Nothing is retried, and
 * no newer cached revision is substituted for the baseline's.
 */
export function injectCadenceService(): CadenceService {
  const editMutation = injectEditCadenceMutation();
  return {
    pending: computed(() => editMutation.isPending()),
    async edit(before, after) {
      try {
        await editMutation.mutateAsync({
          cadenceId: before.id,
          revision: before.revision,
          body: toEditRequest(before.draft, after),
        });
        return { ok: true };
      } catch (error) {
        return readRefusal(error, CADENCE_REFUSALS);
      }
    },
  };
}
