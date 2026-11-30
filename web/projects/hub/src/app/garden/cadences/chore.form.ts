import { required, schema, validate } from '@angular/forms/signals';

import type { ChoreDraft } from '../core/cadence.domain';

// The frontend's own rules for a chore (`decision:ui-toolkit/validate-both`). Those the hub also enforces are written
// again here on purpose. The key is fixed once a chore exists, so it is not judged.
export const choreEditRules = schema<ChoreDraft>((p) => {
  required(p.routine);
  validate(p.scopes, ({ value, valueOf }) =>
    valueOf(p.scopesMode) === 'chosen' && value().length === 0
      ? { kind: 'scopes', message: 'choose at least one scope' }
      : null,
  );
});
