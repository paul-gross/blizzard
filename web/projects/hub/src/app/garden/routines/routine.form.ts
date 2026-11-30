import { disabled, required, schema } from '@angular/forms/signals';

import type { RoutineEditDraft } from '../core/routine.domain';

/** The edit's rules: a routine cannot run without a graph. The urgency is any choice, the tenant default included, and
 * holds disabled until `urgenciesReady` says its options have loaded. */
export function routineEditSchema(urgenciesReady: () => boolean) {
  return schema<RoutineEditDraft>((p) => {
    required(p.graph);
    disabled(p.urgency, () => !urgenciesReady());
  });
}
